import secrets
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from .models import Auction
from .services import group_name


class AuctionDisplayConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.auction_id = self.scope["url_route"]["kwargs"]["auction_id"]
        token = self.scope["url_route"]["kwargs"]["token"]
        if not await self._token_is_valid(self.auction_id, token):
            await self.close(code=4404)
            return
        self.group = group_name(self.auction_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        await self.send_json({"type": "connected", "message": "Live auction updates enabled."})

    async def disconnect(self, close_code):
        if getattr(self, "group", None):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def auction_update(self, event):
        await self.send_json({"type": "auction_state_updated", "version": event.get("version", 0)})

    @database_sync_to_async
    def _token_is_valid(self, auction_id, token):
        auction = Auction.objects.filter(pk=auction_id).only("display_token").first()
        return bool(auction and secrets.compare_digest(auction.display_token, str(token or "")))
