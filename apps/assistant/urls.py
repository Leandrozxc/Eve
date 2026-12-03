from django.urls import path

from . import views

app_name = "assistant"

urlpatterns = [
    path("api/history/", views.assistant_history_api, name="history_api"),
    path("api/chat/", views.assistant_chat_api, name="chat_api"),
    path("api/reset/", views.assistant_reset_api, name="reset_api"),
    path("api/actions/<int:proposal_id>/respond/", views.assistant_action_respond_api, name="action_respond_api"),
]
