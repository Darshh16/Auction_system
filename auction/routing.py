from django.urls import path
from .consumers import AuctionDisplayConsumer

websocket_urlpatterns = [
    path("ws/auctions/<uuid:auction_id>/<str:token>/", AuctionDisplayConsumer.as_asgi(), name="auction-live-socket"),
]
