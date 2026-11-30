import asyncio
import logging
from typing import List, Optional

import firebase_admin
from firebase_admin import messaging

logger = logging.getLogger(__name__)


def _dispatch_multicast(message: messaging.MulticastMessage):
    if hasattr(messaging, "send_each_for_multicast"):
        return messaging.send_each_for_multicast(message)
    return messaging.send_multicast(message)


async def send_fcm_notification(
    tokens: List[str],
    title: str,
    body: str,
    data: Optional[dict] = None,
):
    """
    Sends a push notification to a list of FCM tokens via Firebase Cloud Messaging.
    """
    clean_tokens = [t.strip() for t in (tokens or []) if isinstance(t, str) and t.strip()]
    if not clean_tokens:
        return None

    if not firebase_admin._apps:
        logger.warning("Skipping FCM notification: Firebase Admin SDK is not initialized.")
        return None

    string_data = (
        {str(k): str(v) for k, v in data.items() if v is not None}
        if data
        else None
    )
    message = messaging.MulticastMessage(
        notification=messaging.Notification(
            title=title,
            body=body,
        ),
        data=string_data,
        tokens=clean_tokens,
    )

    try:
        response = await asyncio.to_thread(_dispatch_multicast, message)
        logger.info(f"Successfully sent {response.success_count} notifications")
        if response.failure_count > 0:
            logger.warning(f"Failed to send {response.failure_count} notifications")
        return response
    except Exception as e:
        logger.error(f"Error sending FCM notification: {e}")
        return None

async def send_to_user(db, user_id: int, title: str, body: str, data: Optional[dict] = None):
    """
    Helper to send notification to all devices of a specific user.
    """
    from sqlalchemy.future import select
    from app.db.models import FCMToken
    
    result = await db.execute(select(FCMToken).filter(FCMToken.user_id == user_id))
    tokens = [t.token for t in result.scalars().all()]
    
    if tokens:
        await send_fcm_notification(tokens, title, body, data)
