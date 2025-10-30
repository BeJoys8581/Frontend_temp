from fastapi import APIRouter, Depends, HTTPException, status, Response
from pydantic import BaseModel
from typing import List, Dict
from datetime import datetime
import uuid

from routers.auth import get_current_user
from models import User

router = APIRouter()

class GuestChatMessage(BaseModel):
    sender: str
    content: str
    timestamp: datetime

class GuestChatSession(BaseModel):
    id: str
    title: str
    created_at: datetime
    messages: List[GuestChatMessage] = []

# In-memory storage for guest chats
guest_chats: Dict[str, List[GuestChatSession]] = {}

@router.post("/guest/chat/sessions", response_model=GuestChatSession)
async def create_guest_chat_session(user: User = Depends(get_current_user)):
    if not user or not user.is_guest:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not a guest user")

    guest_id = user.id
    if guest_id not in guest_chats:
        guest_chats[guest_id] = []

    session_id = str(uuid.uuid4())
    new_session = GuestChatSession(
        id=session_id,
        title="New Guest Chat",
        created_at=datetime.utcnow(),
        messages=[]
    )
    guest_chats[guest_id].append(new_session)
    return new_session

@router.get("/guest/chat/sessions", response_model=List[GuestChatSession])
async def get_guest_chat_sessions(user: User = Depends(get_current_user)):
    if not user or not user.is_guest:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not a guest user")

    guest_id = user.id
    return guest_chats.get(guest_id, [])

@router.post("/guest/chat/messages")
async def create_guest_chat_message(session_id: str, sender: str, content: str, user: User = Depends(get_current_user)):
    if not user or not user.is_guest:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not a guest user")

    guest_id = user.id
    if guest_id not in guest_chats:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Guest session not found")

    session = next((s for s in guest_chats[guest_id] if s.id == session_id), None)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Guest session not found")

    new_message = GuestChatMessage(sender=sender, content=content, timestamp=datetime.utcnow())
    session.messages.append(new_message)
    return new_message
