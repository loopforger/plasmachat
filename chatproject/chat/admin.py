from django.contrib import admin

from .models import Message, MessageReaction, MessageStatus, Room, RoomMember

admin.site.register(Room)
admin.site.register(RoomMember)
admin.site.register(Message)
admin.site.register(MessageStatus)
admin.site.register(MessageReaction)
