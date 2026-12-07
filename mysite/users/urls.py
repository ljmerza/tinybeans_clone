from django.urls import include, path

from mysite.agent_api.views import CircleApiTokenDetailView, CircleApiTokenListView
from mysite.ai.views import CircleAiSettingsTestView, CircleAiSettingsView, CircleMilestoneScanView
from mysite.albums.views_milestones import (
    MilestoneSuggestionApproveView,
    MilestoneSuggestionDismissView,
    MilestoneSuggestionListView,
)

from .views import (
    ChildBirthdateView,
    ChildProfileUpgradeConfirmView,
    ChildProfileUpgradeRequestView,
    CircleActivityView,
    CircleChildListView,
    CircleDetailView,
    CircleInvitationAcceptView,
    CircleInvitationCancelView,
    CircleInvitationCreateView,
    CircleInvitationFinalizeView,
    CircleInvitationListView,
    CircleInvitationResendView,
    CircleInvitationRespondView,
    CircleMemberListView,
    CircleMemberRemoveView,
    CircleOnboardingSkipView,
    CircleOnboardingStatusView,
    CirclePetListView,
    EmailPreferencesView,
    NotificationChannelsView,
    NotificationPhoneVerifyView,
    NotificationPhoneView,
    PetProfileDetailView,
    PushSubscriptionView,
    UserCircleListView,
    UserProfileView,
)

urlpatterns = [
    path("me/", UserProfileView.as_view(), name="user-profile"),
    path("me/email-preferences/", EmailPreferencesView.as_view(), name="user-email-preferences"),
    path("me/notification-channels/", NotificationChannelsView.as_view(), name="user-notification-channels"),
    path("me/notification-phone/", NotificationPhoneView.as_view(), name="user-notification-phone"),
    path("me/notification-phone/verify/", NotificationPhoneVerifyView.as_view(), name="user-notification-phone-verify"),
    path("me/push-subscriptions/", PushSubscriptionView.as_view(), name="user-push-subscriptions"),
    path("circle-onboarding/", CircleOnboardingStatusView.as_view(), name="circle-onboarding-status"),
    path("circle-onboarding/skip/", CircleOnboardingSkipView.as_view(), name="circle-onboarding-skip"),
    path("circles/", UserCircleListView.as_view(), name="user-circle-list"),
    path("circles/<int:circle_id>/", CircleDetailView.as_view(), name="circle-detail"),
    path("circles/<int:circle_id>/invitations/", CircleInvitationCreateView.as_view(), name="circle-invitation-create"),
    path(
        "circles/<int:circle_id>/invitations/<uuid:invitation_id>/cancel/",
        CircleInvitationCancelView.as_view(),
        name="circle-invitation-cancel",
    ),
    path(
        "circles/<int:circle_id>/invitations/<uuid:invitation_id>/resend/",
        CircleInvitationResendView.as_view(),
        name="circle-invitation-resend",
    ),
    path("circles/<int:circle_id>/members/", CircleMemberListView.as_view(), name="circle-member-list"),
    path(
        "circles/<int:circle_id>/members/<int:user_id>/", CircleMemberRemoveView.as_view(), name="circle-member-remove"
    ),
    path("circles/<int:circle_id>/activity/", CircleActivityView.as_view(), name="circle-activity"),
    path("circles/<int:circle_id>/pets/", CirclePetListView.as_view(), name="circle-pet-list"),
    path("circles/<int:circle_id>/children/", CircleChildListView.as_view(), name="circle-child-list"),
    path(
        "circles/<int:circle_id>/milestone-suggestions/",
        MilestoneSuggestionListView.as_view(),
        name="circle-milestone-suggestion-list",
    ),
    path(
        "circles/<int:circle_id>/milestone-suggestions/<uuid:suggestion_id>/approve/",
        MilestoneSuggestionApproveView.as_view(),
        name="circle-milestone-suggestion-approve",
    ),
    path(
        "circles/<int:circle_id>/milestone-suggestions/<uuid:suggestion_id>/dismiss/",
        MilestoneSuggestionDismissView.as_view(),
        name="circle-milestone-suggestion-dismiss",
    ),
    path("circles/<int:circle_id>/api-tokens/", CircleApiTokenListView.as_view(), name="circle-api-token-list"),
    path(
        "circles/<int:circle_id>/api-tokens/<uuid:token_id>/",
        CircleApiTokenDetailView.as_view(),
        name="circle-api-token-detail",
    ),
    path("circles/<int:circle_id>/ai-settings/", CircleAiSettingsView.as_view(), name="circle-ai-settings"),
    path(
        "circles/<int:circle_id>/ai-settings/test/",
        CircleAiSettingsTestView.as_view(),
        name="circle-ai-settings-test",
    ),
    path("circles/<int:circle_id>/milestones/scan/", CircleMilestoneScanView.as_view(), name="circle-milestone-scan"),
    # Google Drive backup, export and import (mysite.backups)
    path("", include("mysite.backups.urls")),
    path("invitations/accept/", CircleInvitationAcceptView.as_view(), name="circle-invitation-accept"),
    path("invitations/finalize/", CircleInvitationFinalizeView.as_view(), name="circle-invitation-finalize"),
    path("invitations/pending/", CircleInvitationListView.as_view(), name="circle-invitation-list"),
    path(
        "invitations/<uuid:invitation_id>/respond/",
        CircleInvitationRespondView.as_view(),
        name="circle-invitation-respond",
    ),
    path(
        "child-profiles/<uuid:child_id>/upgrade/request/",
        ChildProfileUpgradeRequestView.as_view(),
        name="child-upgrade-request",
    ),
    path("child-profiles/<uuid:child_id>/", ChildBirthdateView.as_view(), name="child-birthdate"),
    path("child-profiles/upgrade/confirm/", ChildProfileUpgradeConfirmView.as_view(), name="child-upgrade-confirm"),
    path("pets/<uuid:pet_id>/", PetProfileDetailView.as_view(), name="pet-detail"),
]
