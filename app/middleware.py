from aiogram import BaseMiddleware


class UserActivityMiddleware(BaseMiddleware):
    """Track private user activity without retaining message content."""

    async def __call__(self, handler, event, data):
        repo = data.get("repo")
        user_id = None
        if repo is not None:
            message = getattr(event, "message", None) or getattr(event, "edited_message", None)
            if message is not None and message.chat.type == "private" and message.from_user:
                user_id = message.from_user.id
            else:
                callback = getattr(event, "callback_query", None)
                if callback is not None and callback.message is not None and callback.message.chat.type == "private":
                    user_id = callback.from_user.id
            if user_id is not None:
                await repo.record_user_seen(user_id)
        return await handler(event, data)
