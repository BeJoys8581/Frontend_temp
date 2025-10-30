from fastapi import APIRouter, Depends, HTTPException, status, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from database import get_db
from models import User, ChatSession, ChatMessage
from routers.auth import get_current_user
from pydantic import BaseModel
from typing import List
from datetime import datetime
from sqlalchemy.orm import selectinload

router = APIRouter()

class ChatSessionCreate(BaseModel):
    title: str = "New Chat"

class ChatSessionRename(BaseModel):
    new_title: str

class ChatSessionUpdateTitle(BaseModel):
    title: str

class ChatMessageCreate(BaseModel):
    session_id: int
    sender: str
    content: str

class ChatMessageResponse(BaseModel):
    id: int
    session_id: int
    sender: str
    content: str
    timestamp: datetime

    class Config:
        orm_mode = True

class ChatSessionResponse(BaseModel):
    id: int
    user_id: int
    title: str
    created_at: datetime
    messages: List[ChatMessageResponse] = []

    class Config:
        orm_mode = True

@router.post("/chat/sessions", response_model=ChatSessionResponse)
async def create_chat_session(session_data: ChatSessionCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    base_title = session_data.title
    existing_sessions = await db.execute(
        select(ChatSession.title).where(
            ChatSession.user_id == user.id,
            ChatSession.title.startswith(base_title)
        )
    )
    existing_titles = {t[0] for t in existing_sessions.all()}

    new_title = base_title
    counter = 1
    while new_title in existing_titles:
        new_title = f"{base_title} ({counter})"
        counter += 1
    
    new_session = ChatSession(user_id=user.id, title=new_title)
    db.add(new_session)
    await db.commit()
    await db.refresh(new_session)
    
    # Eagerly load the messages relationship to prevent lazy loading issues
    result = await db.execute(
        select(ChatSession)
        .options(selectinload(ChatSession.messages))
        .where(ChatSession.id == new_session.id)
    )
    return result.scalars().one()

@router.get("/chat/sessions", response_model=List[ChatSessionResponse])
async def get_chat_sessions(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    sessions = await db.execute(
        select(ChatSession)
        .options(selectinload(ChatSession.messages))
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.created_at.desc())
    )
    return sessions.scalars().unique().all()

@router.get("/chat/sessions/{session_id}/messages", response_model=List[ChatMessageResponse])
async def get_chat_messages(session_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    session = await db.scalar(select(ChatSession).options(selectinload(ChatSession.messages)).where(ChatSession.id == session_id, ChatSession.user_id == user.id))
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or not owned by user")
    
    messages = await db.execute(select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.timestamp))
    return messages.scalars().all()

@router.post("/chat/messages", response_model=ChatMessageResponse)
async def create_chat_message(message_data: ChatMessageCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    session = await db.scalar(select(ChatSession).where(ChatSession.id == message_data.session_id, ChatSession.user_id == user.id))
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or not owned by user")
    
    new_message = ChatMessage(session_id=message_data.session_id, sender=message_data.sender, content=message_data.content)
    db.add(new_message)
    await db.commit()
    await db.refresh(new_message)
    return new_message

@router.delete("/chat/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat_session(session_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    session = await db.scalar(select(ChatSession).options(selectinload(ChatSession.messages)).where(ChatSession.id == session_id, ChatSession.user_id == user.id))
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or not owned by user")
    
    await db.delete(session)
    await db.commit()
    return

@router.put("/chat/sessions/{session_id}/rename", response_model=ChatSessionResponse)
async def rename_chat_session(session_id: int, rename_data: ChatSessionRename, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    session = await db.scalar(select(ChatSession).options(selectinload(ChatSession.messages)).where(ChatSession.id == session_id, ChatSession.user_id == user.id))
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or not owned by user")
    
    new_title = rename_data.new_title.strip()
    if not new_title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title cannot be empty")

    # Check for duplicate titles and append index if necessary
    existing_sessions = await db.execute(
        select(ChatSession.title)
        .where(ChatSession.user_id == user.id, ChatSession.id != session_id)
    )
    existing_titles = [t[0] for t in existing_sessions.all()]

    final_title = new_title
    counter = 1
    while final_title in existing_titles:
        final_title = f"{new_title} ({counter})"
        counter += 1

    session.title = final_title
    await db.commit()
    await db.refresh(session)
    return session

@router.patch("/chat/sessions/{session_id}/update_title", response_model=ChatSessionResponse)
async def update_chat_session_title(session_id: int, update_data: ChatSessionUpdateTitle, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    
    session = await db.scalar(select(ChatSession).options(selectinload(ChatSession.messages)).where(ChatSession.id == session_id, ChatSession.user_id == user.id))
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or not owned by user")
    
    # Only update if the current title is the default "New Chat" or similar
    # This prevents overwriting user-defined titles
    if session.title.startswith("New Chat") or session.title.startswith("Chat "):
        new_title = update_data.title.strip()
        if not new_title:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title cannot be empty")

        # Check for duplicate titles and append index if necessary
        existing_sessions = await db.execute(
            select(ChatSession.title)
            .where(ChatSession.user_id == user.id, ChatSession.id != session_id)
        )
        existing_titles = [t[0] for t in existing_sessions.all()]

        final_title = new_title
        counter = 1
        while final_title in existing_titles:
            final_title = f"{new_title} ({counter})"
            counter += 1

        session.title = final_title
        await db.commit()
        await db.refresh(session)
    
    return session
