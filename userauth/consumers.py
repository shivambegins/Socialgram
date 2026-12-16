import json
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from .models import GroupMember, GroupMessage, Message, MessageGroup
from .privacy import can_contact, visible_to


def decode_message(text_data):
    try:
        data = json.loads(text_data)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def message_text(data):
    text = data.get('text')
    if isinstance(text, str):
        text = text.strip()
        if 0 < len(text) <= Message._meta.get_field('text').max_length:
            return text
    return ''


async def can_join_group(group_id, user):
    return user.is_authenticated and await GroupMember.objects.filter(
        group_id=group_id, user=user,
    ).aexists()


class ChatConsumer(AsyncWebsocketConsumer):
    """Real-time chat between two users."""

    async def connect(self):
        self.me = self.scope['user']
        self.partner_id = int(self.scope['url_route']['kwargs']['user_id'])
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            await self.close(code=4403)
            return
        # Deterministic room name (same for both directions)
        ids = sorted([self.me.id, int(self.partner_id)])
        self.room = f"chat_{ids[0]}_{ids[1]}"
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, 'room'):
            await self.channel_layer.group_discard(self.room, self.channel_name)

    async def receive(self, text_data):
        text = message_text(decode_message(text_data))
        if not text:
            return
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            await self.close(code=4403)
            return
        msg = await Message.objects.acreate(
            sender=self.me, recipient_id=self.partner_id, text=text,
        )
        await self.channel_layer.group_send(self.room, {
            'type': 'chat_message',
            'text': text,
            'sender_id': self.me.id,
            'sender': self.me.username,
            'time': msg.created_at.strftime('%I:%M %p'),
        })

    async def chat_message(self, event):
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            await self.close(code=4403)
            return
        await self.send(text_data=json.dumps({
            'type': 'chat',
            'text': event['text'],
            'sender_id': event['sender_id'],
            'sender': event['sender'],
            'time': event['time'],
        }))


class CallConsumer(AsyncWebsocketConsumer):
    """WebRTC signaling relay for voice and video calls."""

    async def connect(self):
        self.me = self.scope['user']
        self.partner_id = int(self.scope['url_route']['kwargs']['user_id'])
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            await self.close(code=4403)
            return
        ids = sorted([self.me.id, int(self.partner_id)])
        self.room = f"call_{ids[0]}_{ids[1]}"
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if not hasattr(self, 'room'):
            return
        await self.channel_layer.group_discard(self.room, self.channel_name)
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            return
        # Notify partner when someone leaves
        await self.channel_layer.group_send(self.room, {
            'type': 'call_signal',
            'signal': {'type': 'call-ended'},
            'sender_id': self.me.id,
        })

    async def receive(self, text_data):
        data = decode_message(text_data)
        if not data:
            return
        if not await database_sync_to_async(can_contact)(self.me.pk, self.partner_id):
            await self.close(code=4403)
            return
        
        if data.get('type') == 'incoming-call':
            await self.channel_layer.group_send(f'user_notifications_{self.partner_id}', {
                'type': 'send_notification',
                'notification_type': 'incoming_call',
                'caller_name': self.me.username,
                'caller_id': self.me.id,
                'is_video': data.get('callType') == 'video',
                'group_id': None
            })

        # Forward any WebRTC signal (offer, answer, ice-candidate, call-ended, call-rejected)
        await self.channel_layer.group_send(self.room, {
            'type': 'call_signal',
            'signal': data,
            'sender_id': self.me.id,
        })

    async def call_signal(self, event):
        # Only forward to the OTHER person in the room
        if event['sender_id'] != self.me.id and await database_sync_to_async(can_contact)(
            self.me.pk, self.partner_id,
        ):
            await self.send(text_data=json.dumps(event['signal']))

class GroupChatConsumer(AsyncWebsocketConsumer):
    """Real-time group chat."""

    async def connect(self):
        self.me = self.scope['user']
        self.group_id = self.scope['url_route']['kwargs']['group_id']
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        self.room = f"group_chat_{self.group_id}"
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, 'room'):
            await self.channel_layer.group_discard(self.room, self.channel_name)

    async def receive(self, text_data):
        text = message_text(decode_message(text_data))
        if not text:
            return
            
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        msg = await GroupMessage.objects.acreate(
            group_id=self.group_id, sender=self.me, text=text,
        )
        await self.channel_layer.group_send(self.room, {
            'type': 'group_chat_message',
            'text': text,
            'sender_id': self.me.id,
            'sender': self.me.username,
            'time': msg.created_at.strftime('%I:%M %p'),
        })

    async def group_chat_message(self, event):
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        if not await database_sync_to_async(can_contact)(self.me.pk, event['sender_id']):
            return
        await self.send(text_data=json.dumps({
            'type': 'chat',
            'text': event['text'],
            'sender_id': event['sender_id'],
            'sender': event['sender'],
            'time': event['time'],
        }))

class GroupCallConsumer(AsyncWebsocketConsumer):
    """WebRTC signaling relay for Full Mesh multi-party group calls."""

    async def connect(self):
        self.me = self.scope['user']
        self.group_id = self.scope['url_route']['kwargs']['group_id']
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        self.room = f"group_call_{self.group_id}"
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if not hasattr(self, 'room'):
            return
        await self.channel_layer.group_discard(self.room, self.channel_name)
        # Notify others that this peer left
        await self.channel_layer.group_send(self.room, {
            'type': 'call_signal',
            'signal': {'type': 'peer-left', 'peer_id': self.me.id},
            'sender_id': self.me.id,
        })

    async def receive(self, text_data):
        data = decode_message(text_data)
        if not data:
            return
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        
        if data.get('type') == 'peer-joined':
            grp = await database_sync_to_async(MessageGroup.objects.get)(id=self.group_id)
            recipients = visible_to(grp.members.exclude(user=self.me), self.me, 'user_id')
            members = await database_sync_to_async(list)(recipients)
            for member in members:
                if member.user_id != self.me.id:
                    await self.channel_layer.group_send(f'user_notifications_{member.user_id}', {
                        'type': 'send_notification',
                        'notification_type': 'incoming_call',
                        'caller_name': f'{self.me.username} (Group: {grp.name})',
                        'caller_id': None,
                        'is_video': False,
                        'group_id': str(self.group_id)
                    })

        # Append sender_id so receivers know who the signal is from
        data['sender_id'] = self.me.id
        
        # If signal is targeted at a specific peer, pass target_id
        await self.channel_layer.group_send(self.room, {
            'type': 'call_signal',
            'signal': data,
            'sender_id': self.me.id,
            'target_id': data.get('target_id')
        })

    async def call_signal(self, event):
        # Don't send back to self
        if event['sender_id'] == self.me.id:
            return
            
        # If target_id is specified, only send to that peer
        target = event.get('target_id')
        if target and target != self.me.id:
            return
        if not await can_join_group(self.group_id, self.me):
            await self.close(code=4403)
            return
        if not await database_sync_to_async(can_contact)(self.me.pk, event['sender_id']):
            return
        await self.send(text_data=json.dumps(event['signal']))

class NotificationConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        if self.scope['user'].is_anonymous:
            await self.close()
            return
        self.me = self.scope['user']
        self.room = f"user_notifications_{self.me.id}"
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if not self.scope['user'].is_anonymous:
            await self.channel_layer.group_discard(self.room, self.channel_name)

    async def receive(self, text_data):
        pass

    async def send_notification(self, event):
        caller_id = event.get('caller_id')
        if caller_id is not None and not await database_sync_to_async(can_contact)(
            self.me.pk, caller_id,
        ):
            return
        # Send only the relevant data to the client (exclude channel layer's 'type' key)
        payload = {
            'notification_type': event.get('notification_type'),
            'caller_name': event.get('caller_name'),
            'caller_id': event.get('caller_id'),
            'is_video': event.get('is_video'),
            'group_id': event.get('group_id'),
        }
        await self.send(text_data=json.dumps(payload))



