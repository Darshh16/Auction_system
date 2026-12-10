from datetime import datetime
from zoneinfo import ZoneInfo
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from auction.models import (
    Auction, AuctionState, Team, Category, PlayerProfile, PlayerRegistration,
    AuctionLot, AuctionRound, AuctionAttempt, Bid, PlayerSale,
)
from auction.services import record_audit


class Command(BaseCommand):
    help = "Create a realistic local demo auction and an operator login. Development only."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="operator", help="Local administrator username (default: operator).")
        parser.add_argument("--password", required=True, help="Password for the local demo operator; do not reuse a production password.")
        parser.add_argument("--reset", action="store_true", help="Replace the existing seeded demo auction if it exists.")

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo is disabled when DEBUG=0.")
        password = options["password"]
        if len(password) < 10:
            raise CommandError("Use a demo password with at least 10 characters.")
        username = options["username"].strip()
        User = get_user_model()
        user, _ = User.objects.get_or_create(username=username, defaults={"email": "operator@local.test"})
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.set_password(password)
        user.save()

        demo_name = "Bhayandar Premier League · Demo"
        existing = Auction.objects.filter(name=demo_name).first()
        if existing and not options["reset"]:
            self.stdout.write(self.style.WARNING(f"Demo auction already exists: {existing.pk}. Use --reset to rebuild it."))
            self.stdout.write(self.style.SUCCESS(f"Operator '{username}' is ready."))
            return
        with transaction.atomic():
            if existing:
                existing.delete()
            scheduled = timezone.make_aware(datetime(2027, 1, 17, 18, 30), ZoneInfo("Asia/Kolkata"))
            auction = Auction.objects.create(
                name=demo_name,
                league_name="Bhayandar Community Cricket League",
                venue="Bhayandar West Community Ground",
                scheduled_at=scheduled,
                time_zone="Asia/Kolkata",
                initial_purse=50000,
                default_base_price=1000,
                bid_increment=1000,
                default_squad_limit=8,
                status=Auction.Status.LIVE,
                created_by=user,
            )
            state = AuctionState.objects.create(auction=auction, version=1)
            category_specs = [
                ("Category A", "#786cf2", "Premium all-round and match-winning profiles"),
                ("Category B", "#18a58e", "Strong core squad options"),
                ("Category C", "#e58e3e", "Specialist and emerging players"),
                ("Category D", "#d65e83", "Developing talent"),
            ]
            categories = [Category.objects.create(auction=auction, name=name, color=color, description=desc, display_order=i) for i, (name, color, desc) in enumerate(category_specs)]
            team_names = ["Marina Strikers", "Creek Falcons", "Hillview Titans", "Sea Breeze XI", "Metro Mavericks", "Skyline Royals"]
            teams = [Team.objects.create(auction=auction, name=name, captain_name=f"Captain {i + 1}", initial_purse=50000, remaining_purse=50000, squad_limit=8) for i, name in enumerate(team_names)]
            round_one = AuctionRound.objects.create(auction=auction, number=1, name="Round 1")
            names = [
                ("Aarav Mehta", "all_rounder", 27), ("Kabir Shah", "batter", 25), ("Ishaan Patil", "bowler", 23),
                ("Rohan Kulkarni", "wicketkeeper", 28), ("Aditya Nair", "all_rounder", 30), ("Vivaan Desai", "batter", 21),
                ("Reyansh Joshi", "bowler", 26), ("Arjun Iyer", "all_rounder", 24), ("Neil Fernandes", "batter", 29),
                ("Samar Rao", "bowler", 22), ("Dev Malhotra", "wicketkeeper", 31), ("Yash Bhat", "all_rounder", 20),
                ("Kiaan Shah", "batter", 27), ("Ayaan D'Souza", "bowler", 24), ("Parth Soni", "all_rounder", 32),
                ("Dhruv Menon", "batter", 19), ("Nikhil More", "bowler", 33), ("Om Jadhav", "wicketkeeper", 22),
            ]
            lots = []
            for index, (name, role, age) in enumerate(names):
                # Reserved, non-routable synthetic numbers for demo data only.
                mobile = f"+9100000{index + 1:04d}"
                player = PlayerProfile.objects.create(
                    full_name=name,
                    mobile=mobile,
                    mobile_verified_at=timezone.now(),
                    age=age,
                    society_or_building=["Mira Road", "Bhayandar East", "Bhayandar West", "Navghar"][index % 4],
                    playing_role=role,
                    batting_style="right" if index % 3 else "left",
                    bowling_style=["pace", "spin", "both", "none"][index % 4],
                    experience=["League regular", "Weekend club cricket", "Inter-society cricket", "Emerging player"][index % 4],
                )
                registration = PlayerRegistration.objects.create(auction=auction, player=player, status=PlayerRegistration.Status.APPROVED, reviewed_at=timezone.now(), reviewed_by=user)
                lot = AuctionLot.objects.create(auction=auction, registration=registration, player=player, category=categories[index % len(categories)], base_price=1000 if index < 8 else 500)
                lots.append(lot)

            # A completed sale provides a realistic purse/squad snapshot.
            sold_attempt = AuctionAttempt.objects.create(lot=lots[0], round=round_one, status=AuctionAttempt.Status.SOLD, base_price=1000, category_name=categories[0].name, final_price=5000, winning_team=teams[1], selected_by=user, closed_at=timezone.now())
            lots[0].status = AuctionLot.Status.SOLD
            lots[0].save(update_fields=["status"])
            bid_team_cycle = [teams[0], teams[1], teams[0], teams[2], teams[1]]
            for seq, (amount, bid_team) in enumerate(zip([1000, 2000, 3000, 4000, 5000], bid_team_cycle), start=1):
                Bid.objects.create(attempt=sold_attempt, team=bid_team, amount=amount, sequence_number=seq, created_by=user)
            teams[1].remaining_purse -= 5000
            teams[1].save(update_fields=["remaining_purse"])
            PlayerSale.objects.create(attempt=sold_attempt, auction=auction, lot=lots[0], winning_team=teams[1], final_price=5000, confirmed_by=user)

            # One unsold attempt is ready to re-enter in a later round.
            unsold_attempt = AuctionAttempt.objects.create(lot=lots[1], round=round_one, status=AuctionAttempt.Status.UNSOLD, base_price=1000, category_name=categories[1].name, selected_by=user, closed_at=timezone.now())
            lots[1].status = AuctionLot.Status.AVAILABLE
            lots[1].save(update_fields=["status"])

            # Current lot with a single valid opening bid; operators can continue it.
            current_attempt = AuctionAttempt.objects.create(lot=lots[2], round=round_one, status=AuctionAttempt.Status.BIDDING, base_price=1000, category_name=categories[2].name, selected_by=user)
            lots[2].status = AuctionLot.Status.BIDDING
            lots[2].save(update_fields=["status"])
            Bid.objects.create(attempt=current_attempt, team=teams[0], amount=1000, sequence_number=1, created_by=user)
            state.current_attempt = current_attempt
            state.featured_attempt = current_attempt
            state.timer_duration_seconds = 45
            state.timer_remaining_seconds = 45
            state.version = 12
            state.save()
            record_audit(auction, user, "demo_auction_seeded", "auction", auction.pk, after={"teams": len(teams), "players": len(lots), "sample_sales": 1})

        self.stdout.write(self.style.SUCCESS(f"Created demo auction '{demo_name}'."))
        self.stdout.write(self.style.SUCCESS(f"Sign in at /login/ as '{username}' with the password you supplied."))
        self.stdout.write(self.style.WARNING("The seeded profiles use synthetic mobile numbers and are for local demo only."))
