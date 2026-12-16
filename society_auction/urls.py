from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path
from auction import api, views

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(template_name="auction/login.html", redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.dashboard, name="dashboard"),

    path("auctions/new/", views.auction_new, name="auction-new"),
    path("auctions/<uuid:auction_id>/", views.auction_setup, name="auction-setup"),
    path("auctions/<uuid:auction_id>/teams/", views.teams_page, name="teams"),
    path("auctions/<uuid:auction_id>/teams/<int:team_id>/edit/", views.team_edit, name="team-edit"),
    path("auctions/<uuid:auction_id>/teams/<int:team_id>/purse/", views.team_purse_adjust, name="team-purse-adjust"),
    path("auctions/<uuid:auction_id>/teams/<int:team_id>/toggle/", views.team_toggle, name="team-toggle"),
    path("auctions/<uuid:auction_id>/teams/<int:team_id>/history/", views.team_detail, name="team-detail"),
    path("auctions/<uuid:auction_id>/categories/", views.categories_page, name="categories"),
    path("auctions/<uuid:auction_id>/categories/<int:category_id>/edit/", views.category_edit, name="category-edit"),
    path("auctions/<uuid:auction_id>/players/", views.players_page, name="players"),
    path("auctions/<uuid:auction_id>/players/<int:registration_id>/review/", views.review_registration, name="review-registration"),
    path("auctions/<uuid:auction_id>/players/<int:registration_id>/add/", views.add_to_pool, name="add-to-pool"),
    path("auctions/<uuid:auction_id>/players/<int:registration_id>/edit/", views.player_edit, name="player-edit"),
    path("auctions/<uuid:auction_id>/pool/<int:lot_id>/edit/", views.update_lot, name="update-lot"),
    path("auctions/<uuid:auction_id>/pool/<int:lot_id>/remove/", views.remove_from_pool, name="remove-from-pool"),
    path("auctions/<uuid:auction_id>/console/", views.console_page, name="console"),
    path("auctions/<uuid:auction_id>/console/snapshot/", api.console_snapshot_api, name="console-snapshot"),
    path("auctions/<uuid:auction_id>/console/players/", api.console_players_api, name="console-players"),
    path("auctions/<uuid:auction_id>/console/action/", api.auction_action_api, name="auction-action"),
    path("auctions/<uuid:auction_id>/reports/", views.reports_page, name="reports"),
    path("auctions/<uuid:auction_id>/reports/<str:report>.csv", views.export_csv, name="export-csv"),
    path("auctions/<uuid:auction_id>/audit/", views.audit_page, name="audit"),

    path("register/<uuid:auction_id>/", views.registration_page, name="registration"),
    path("api/registration/<uuid:auction_id>/otp/request/", api.registration_request_otp_api, name="registration-request-otp"),
    path("api/registration/<uuid:auction_id>/otp/verify/", api.registration_verify_otp_api, name="registration-verify-otp"),
    path("api/registration/<uuid:auction_id>/submit/", api.registration_submit_api, name="registration-submit"),
    path("display/<uuid:auction_id>/<str:token>/", views.projector_page, name="projector"),
    path("display/<uuid:auction_id>/<str:token>/snapshot/", api.public_snapshot_api, name="public-snapshot"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
