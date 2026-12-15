
import json
from datetime import timedelta
from uuid import uuid4

from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase, override_settings, Client
from django.utils import timezone
from django.core.cache import cache

from society_auction.asgi import application

from .models import (
    Auction,
    AuctionState,
    Team,
    Category,
    PlayerProfile,
    PlayerRegistration,
    AuctionLot,
    AuctionRound,
    AuctionAttempt,
    Bid,
    PlayerSale,
    AuditLog,
)
from .services import (
    DomainError,
    execute_action,
    build_admin_snapshot,
    build_public_snapshot,
    group_name,
)
from .otp import request_otp, verify_otp, OTPError


class AuctionEngineTests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.operator = User.objects.create_user(
            username="auction-master",
            password="secure-passphrase-123",
            is_staff=True,
        )

        self.auction = Auction.objects.create(
            name="Test Society League",
            league_name="Test Society",
            scheduled_at=timezone.now() + timedelta(days=10),
            time_zone="Asia/Kolkata",
            initial_purse=1000,
            default_base_price=100,
            bid_increment=100,
            default_squad_limit=9,
            status=Auction.Status.READY,
            created_by=self.operator,
        )

        self.state = AuctionState.objects.create(auction=self.auction)

        self.category = Category.objects.create(
            auction=self.auction,
            name="Category A",
            color="#2563eb",
        )

        team_names = [
            "Falcons",
            "Strikers",
            "Titans",
            "Warriors",
            "Royals",
            "Challengers",
        ]

        self.teams = []

        for index, team_name in enumerate(team_names):
            self.teams.append(
                Team.objects.create(
                    auction=self.auction,
                    name=team_name,
                    captain_name=f"Captain {index + 1}",
                    captain_mobile=f"+9198880000{index + 1}",
                    initial_purse=1000,
                    remaining_purse=1000,
                    squad_limit=9,
                )
            )

        # SPL-9 has 48 auctioned players (6 captains are already assigned).
        self.players = []

        player_names = [
            "Aarav Mehta",
            "Kabir Shah",
            "Ishaan Patil",
        ]

        player_names.extend(
            f"Reserve Player {index:02d}"
            for index in range(4, 49)
        )

        for index, name in enumerate(player_names):

            player = PlayerProfile.objects.create(
                full_name=name,
                mobile=f"+919999{index:06d}",
                mobile_verified_at=timezone.now(),
                playing_role=PlayerProfile.Role.BATTER,
            )

            registration = PlayerRegistration.objects.create(
                auction=self.auction,
                player=player,
                status=PlayerRegistration.Status.APPROVED,
            )

            lot = AuctionLot.objects.create(
                auction=self.auction,
                registration=registration,
                player=player,
                category=self.category,
                base_price=100,
            )

            self.players.append((player, registration, lot))

    def action(self, action, **payload):
        return execute_action(
            self.auction.pk,
            self.operator,
            action,
            payload,
        )

    def start_and_open_player(self, lot=None):

        if self.auction.status == Auction.Status.READY:
            self.action("start-auction")
            self.auction.refresh_from_db()

        lot = lot or self.players[0][2]

        self.action("select-player", lot_id=str(lot.pk))
        self.action("start-bidding")

        return AuctionState.objects.get(
            auction=self.auction
        ).current_attempt

    def test_bidding_and_sale_work_with_fewer_remaining_players_than_squad_slots(self):

        # Keep only the current player in the auction pool.
        current_lot = self.players[0][2]

        AuctionLot.objects.filter(
            auction=self.auction
        ).exclude(
            pk=current_lot.pk
        ).delete()

        self.start_and_open_player(current_lot)

        # A team can bid even though the remaining pool cannot fill
        # all the remaining squad slots.
        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        # The sale should also succeed without future-purse reservation.
        self.action("sell")

        self.teams[0].refresh_from_db()
        current_lot.refresh_from_db()

        self.assertEqual(self.teams[0].remaining_purse, 900)

        self.assertEqual(
            current_lot.status,
            AuctionLot.Status.SOLD,
        )

        self.assertTrue(
            PlayerSale.objects.filter(
                lot=current_lot,
                winning_team=self.teams[0],
            ).exists()
        )

    def test_first_and_subsequent_bids_use_category_increment_and_sequence(self):

        attempt = self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        self.action(
            "bid",
            team_id=self.teams[1].pk,
            idempotency_key=str(uuid4()),
        )

        third_team = self.teams[2]

        self.action(
            "bid",
            team_id=third_team.pk,
            idempotency_key=str(uuid4()),
        )

        bids = list(
            attempt.bids.order_by("sequence_number")
        )

        self.assertEqual(
            [bid.amount for bid in bids],
            [100, 200, 300],
        )

        self.assertEqual(
            [bid.sequence_number for bid in bids],
            [1, 2, 3],
        )

        self.teams[0].refresh_from_db()

        self.assertEqual(
            self.teams[0].remaining_purse,
            1000,
            "A bid alone must not deduct purse.",
        )

    def test_category_specific_increment_controls_next_bid(self):

        self.category.bid_increment = 150
        self.category.save(update_fields=["bid_increment"])

        attempt = self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        self.action(
            "bid",
            team_id=self.teams[1].pk,
            idempotency_key=str(uuid4()),
        )

        bids = list(
            attempt.bids.order_by("sequence_number")
        )

        self.assertEqual(
            [bid.amount for bid in bids],
            [100, 250],
        )

        self.assertEqual(
            build_admin_snapshot(self.auction)["state"]["current"]["bid_increment"],
            150,
        )

        self.assertEqual(
            build_public_snapshot(self.auction)["state"]["current"]["next_bid"],
            400,
        )

    def test_team_cannot_bid_twice_consecutively(self):

        self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        with self.assertRaises(DomainError):
            self.action(
                "bid",
                team_id=self.teams[0].pk,
                idempotency_key=str(uuid4()),
            )

    def test_stale_console_version_is_rejected(self):

        self.start_and_open_player()

        version = AuctionState.objects.get(
            auction=self.auction
        ).version

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
            expected_version=version,
        )

        with self.assertRaises(DomainError):
            self.action(
                "bid",
                team_id=self.teams[1].pk,
                idempotency_key=str(uuid4()),
                expected_version=version,
            )

    def test_undoed_bid_can_be_declared_unsold(self):

        self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        self.action(
            "undo-bid",
            reason="Wrong paddle recorded",
        )

        self.action("unsold")

        attempt = AuctionAttempt.objects.first()

        self.assertEqual(
            attempt.status,
            AuctionAttempt.Status.UNSOLD,
        )

    def test_bid_is_idempotent(self):

        self.start_and_open_player()

        key = str(uuid4())

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=key,
        )

        first_version = AuctionState.objects.get(
            auction=self.auction
        ).version

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=key,
        )

        self.assertEqual(
            Bid.objects.filter(idempotency_key=key).count(),
            1,
        )

        self.assertEqual(
            AuctionState.objects.get(auction=self.auction).version,
            first_version,
        )

    def test_sale_is_atomic_and_deducts_exact_amount(self):

        attempt = self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        self.action(
            "bid",
            team_id=self.teams[1].pk,
            idempotency_key=str(uuid4()),
        )

        self.action("sell")

        self.teams[1].refresh_from_db()
        self.players[0][2].refresh_from_db()

        self.assertEqual(
            self.teams[1].remaining_purse,
            800,
        )

        self.assertEqual(
            self.players[0][2].status,
            AuctionLot.Status.SOLD,
        )

        sale = PlayerSale.objects.get(attempt=attempt)

        self.assertEqual(sale.final_price, 200)
        self.assertEqual(sale.winning_team, self.teams[1])

        self.assertIsNone(
            AuctionState.objects.get(
                auction=self.auction
            ).current_attempt_id
        )

    def test_sold_requires_valid_bid(self):

        self.start_and_open_player()

        with self.assertRaises(DomainError):
            self.action("sell")

    def test_low_purse_team_cannot_bid(self):

        self.start_and_open_player()

        self.teams[0].remaining_purse = 50
        self.teams[0].save(update_fields=["remaining_purse"])

        with self.assertRaises(DomainError):
            self.action(
                "bid",
                team_id=self.teams[0].pk,
                idempotency_key=str(uuid4()),
            )

    def test_squad_limit_disables_bidding(self):

        old_round = AuctionRound.objects.create(
            auction=self.auction,
            number=90,
            name="Old",
        )

        old_attempt = AuctionAttempt.objects.create(
            lot=self.players[1][2],
            round=old_round,
            status=AuctionAttempt.Status.SOLD,
            base_price=100,
            category_name="Category A",
        )

        PlayerSale.objects.create(
            attempt=old_attempt,
            auction=self.auction,
            lot=self.players[1][2],
            winning_team=self.teams[0],
            final_price=100,
        )

        self.players[1][2].status = AuctionLot.Status.SOLD
        self.players[1][2].save(update_fields=["status"])

        self.start_and_open_player(self.players[2][2])

        self.teams[0].squad_limit = 2
        self.teams[0].save(update_fields=["squad_limit"])

        with self.assertRaises(DomainError):
            self.action(
                "bid",
                team_id=self.teams[0].pk,
                idempotency_key=str(uuid4()),
            )

    def test_unsold_player_can_only_return_in_later_round(self):

        self.start_and_open_player()

        self.action("unsold")

        lot = self.players[0][2]

        with self.assertRaises(DomainError):
            self.action(
                "select-player",
                lot_id=str(lot.pk),
            )

        self.action("new-round")

        self.action(
            "select-player",
            lot_id=str(lot.pk),
        )

        attempt = AuctionState.objects.get(
            auction=self.auction
        ).current_attempt

        self.assertEqual(attempt.round.number, 2)

    def test_undo_bid_keeps_original_record_and_logs_reason(self):

        self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        bid = Bid.objects.get(
            attempt=AuctionState.objects.get(
                auction=self.auction
            ).current_attempt
        )

        self.action(
            "undo-bid",
            reason="Wrong paddle recorded",
        )

        bid.refresh_from_db()

        self.assertTrue(bid.is_reversed)

        self.assertTrue(
            AuditLog.objects.filter(
                action="bid_reversed",
                reason="Wrong paddle recorded",
            ).exists()
        )

    def test_sale_reversal_restores_purse_and_returns_player(self):

        self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        self.action("sell")

        sale = PlayerSale.objects.get(
            auction=self.auction
        )

        self.action(
            "reverse-sale",
            sale_id=sale.pk,
            reason="Operator confirmed the wrong player",
        )

        sale.refresh_from_db()
        self.teams[0].refresh_from_db()
        self.players[0][2].refresh_from_db()

        self.assertEqual(
            sale.status,
            PlayerSale.Status.REVERSED,
        )

        self.assertEqual(
            self.teams[0].remaining_purse,
            1000,
        )

        self.assertEqual(
            self.players[0][2].status,
            AuctionLot.Status.AVAILABLE,
        )

    def test_pause_stops_timer_and_resume_keeps_it_stopped(self):

        self.start_and_open_player()

        self.action("timer-start")
        self.action("pause")

        auction = Auction.objects.get(
            pk=self.auction.pk
        )

        state = AuctionState.objects.get(
            auction=auction
        )

        self.assertEqual(
            auction.status,
            Auction.Status.PAUSED,
        )

        self.assertFalse(state.timer_running)

        self.action("resume")

        auction.refresh_from_db()
        state.refresh_from_db()

        self.assertEqual(
            auction.status,
            Auction.Status.LIVE,
        )

        self.assertFalse(state.timer_running)

    def test_public_snapshot_never_contains_player_or_captain_contact_details(self):

        self.teams[0].captain_name = "Private Captain Name"
        self.teams[0].captain_mobile = "+919812345678"

        self.teams[0].save(
            update_fields=["captain_name", "captain_mobile"]
        )

        self.start_and_open_player()

        public = build_public_snapshot(self.auction)
        serialized = json.dumps(public)

        self.assertNotIn(
            self.players[0][0].mobile,
            serialized,
        )

        self.assertNotIn(
            "Private Captain Name",
            serialized,
        )

        self.assertNotIn(
            "+919812345678",
            serialized,
        )

        self.assertIn("current", public["state"])
        self.assertNotIn("display_token", public["auction"])

    def test_console_player_search_is_server_filtered_and_paginated(self):

        for index in range(27):

            player = PlayerProfile.objects.create(
                full_name=f"Extra Player {index:02d}",
                mobile=f"+91998877{index:04d}",
                mobile_verified_at=timezone.now(),
                playing_role=PlayerProfile.Role.BOWLER,
            )

            registration = PlayerRegistration.objects.create(
                auction=self.auction,
                player=player,
                status=PlayerRegistration.Status.APPROVED,
            )

            AuctionLot.objects.create(
                auction=self.auction,
                registration=registration,
                player=player,
                category=self.category,
                base_price=100,
            )

        client = Client(HTTP_HOST="localhost")
        client.force_login(self.operator)

        first = client.get(
            f"/auctions/{self.auction.pk}/console/players/"
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["total"], 75)
        self.assertEqual(len(first.json()["players"]), 25)
        self.assertTrue(first.json()["has_next"])

        second = client.get(
            f"/auctions/{self.auction.pk}/console/players/?page=2"
        )

        self.assertEqual(
            len(second.json()["players"]),
            25,
        )

        third = client.get(
            f"/auctions/{self.auction.pk}/console/players/?page=3"
        )

        self.assertEqual(
            len(third.json()["players"]),
            25,
        )

        self.assertFalse(third.json()["has_next"])

        filtered = client.get(
            f"/auctions/{self.auction.pk}/console/players/?q=Kabir"
        )

        self.assertEqual(filtered.json()["total"], 1)
        self.assertEqual(
            filtered.json()["players"][0]["name"],
            "Kabir Shah",
        )

    def test_unsold_player_is_held_for_a_later_round(self):

        self.start_and_open_player()
        self.action("unsold")

        client = Client(HTTP_HOST="localhost")
        client.force_login(self.operator)

        response = client.get(
            f"/auctions/{self.auction.pk}/console/players/"
        )

        self.assertEqual(response.status_code, 200)

        player_ids = {
            item["id"]
            for item in response.json()["players"]
        }

        self.assertNotIn(
            str(self.players[0][2].pk),
            player_ids,
        )

        self.assertEqual(
            response.json()["total"],
            47,
        )

    def test_refreshable_admin_snapshot_contains_persisted_state(self):

        self.start_and_open_player()

        self.action(
            "bid",
            team_id=self.teams[0].pk,
            idempotency_key=str(uuid4()),
        )

        snapshot = build_admin_snapshot(self.auction)

        self.assertEqual(
            snapshot["state"]["current"]["current_bid"],
            100,
        )

        self.assertEqual(
            snapshot["teams"][0]["remaining_purse"],
            1000,
        )


class RegistrationOTPTests(TestCase):

    def setUp(self):
        # Prevent rate-limit state from leaking between tests.
        cache.clear()

    @override_settings(DEBUG=True, OTP_MODE="console")
    def test_development_otp_is_one_time_and_hash_backed(self):

        email = "player@example.com"

        verified_email, code = request_otp(
            email,
            "127.0.0.1",
        )

        self.assertEqual(verified_email, email)
        self.assertTrue(code)

        verified = verify_otp(email, code)

        self.assertEqual(verified, email)

        # OTP must not be reusable.
        with self.assertRaises(OTPError):
            verify_otp(email, code)

    @override_settings(DEBUG=True, OTP_MODE="console")
    def test_registration_api_end_to_end(self):

        auction = Auction.objects.create(
            name="Public Registration",
            league_name="Society League",
            scheduled_at=timezone.now() + timedelta(days=2),
            time_zone="Asia/Kolkata",
            initial_purse=10000,
            default_base_price=100,
            bid_increment=100,
            default_squad_limit=8,
            status=Auction.Status.REGISTRATION_OPEN,
        )

        client = Client()
        email = "player@example.com"
        mobile = "9876543210"

        request_response = client.post(
            f"/api/registration/{auction.pk}/otp/request/",
            data=json.dumps({
                "mobile": mobile,
                "email": email,
            }),
            content_type="application/json",
            REMOTE_ADDR="198.51.100.23",
        )

        self.assertEqual(
            request_response.status_code,
            200,
            request_response.content,
        )

        code = request_response.json()["dev_code"]

        verify_response = client.post(
            f"/api/registration/{auction.pk}/otp/verify/",
            data=json.dumps({
                "email": email,
                "code": code,
            }),
            content_type="application/json",
            REMOTE_ADDR="198.51.100.23",
        )

        self.assertEqual(
            verify_response.status_code,
            200,
            verify_response.content,
        )

        submit_response = client.post(
            f"/api/registration/{auction.pk}/submit/",
            {
                "full_name": "Player Example",
                "playing_role": "all_rounder",
                "age": "24",
                "society_or_building": "North Court",
                "experience": "Local league cricket",
            },
            REMOTE_ADDR="198.51.100.23",
        )

        self.assertEqual(
            submit_response.status_code,
            201,
            submit_response.content,
        )

        self.assertEqual(
            PlayerRegistration.objects.filter(
                auction=auction,
                status=PlayerRegistration.Status.PENDING,
            ).count(),
            1,
        )

        player = PlayerProfile.objects.get(
            full_name="Player Example"
        )

        self.assertEqual(
            player.mobile,
            "+919876543210",
        )

        self.assertEqual(
            player.email,
            email,
        )

        self.assertIsNotNone(
            player.email_verified_at
        )

        # Contact details must not be returned in the public response.
        self.assertNotIn("mobile", submit_response.json())
        self.assertNotIn("email", submit_response.json())

    def test_registration_portal_is_closed_outside_open_status(self):

        auction = Auction.objects.create(
            name="Closed",
            league_name="Society League",
            scheduled_at=timezone.now() + timedelta(days=2),
            time_zone="Asia/Kolkata",
            initial_purse=10000,
            default_base_price=100,
            bid_increment=100,
            default_squad_limit=8,
            status=Auction.Status.DRAFT,
        )

        response = Client().post(
            f"/api/registration/{auction.pk}/otp/request/",
            data=json.dumps({
                "mobile": "9876543210",
                "email": "player@example.com",
            }),
            content_type="application/json",
        )

        self.assertEqual(
            response.status_code,
            403,
        )


class ProjectorWebSocketTests(TransactionTestCase):

    reset_sequences = True

    def setUp(self):

        self.auction = Auction.objects.create(
            name="Socket Test",
            league_name="Socket League",
            scheduled_at=timezone.now() + timedelta(days=1),
            time_zone="Asia/Kolkata",
            initial_purse=10000,
            default_base_price=100,
            bid_increment=100,
            default_squad_limit=8,
            status=Auction.Status.READY,
        )

        AuctionState.objects.create(
            auction=self.auction
        )

    async def test_read_only_display_subscribes_to_state_invalidations(self):

        path = (
            f"/ws/auctions/{self.auction.pk}/"
            f"{self.auction.display_token}/"
        )

        communicator = WebsocketCommunicator(
            application,
            path,
            headers=[
                (b"origin", b"http://localhost"),
                (b"host", b"localhost"),
            ],
        )

        connected, _ = await communicator.connect()

        self.assertTrue(connected)

        welcome = await communicator.receive_json_from(timeout=3)

        self.assertEqual(
            welcome["type"],
            "connected",
        )

        await get_channel_layer().group_send(
            group_name(self.auction.pk),
            {
                "type": "auction.update",
                "version": 7,
            },
        )

        update = await communicator.receive_json_from(timeout=3)

        self.assertEqual(
            update,
            {
                "type": "auction_state_updated",
                "version": 7,
            },
        )

        await communicator.disconnect()

    async def test_invalid_projector_token_is_rejected(self):

        communicator = WebsocketCommunicator(
            application,
            f"/ws/auctions/{self.auction.pk}/wrong-token/",
            headers=[
                (b"origin", b"http://localhost"),
                (b"host", b"localhost"),
            ],
        )

        connected, _ = await communicator.connect()

        self.assertFalse(connected)
