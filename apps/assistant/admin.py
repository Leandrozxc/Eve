from django.contrib import admin

from .models import AssistantActionProposal, AssistantConversation, AssistantMessage

admin.site.register(AssistantConversation)
admin.site.register(AssistantMessage)
admin.site.register(AssistantActionProposal)
