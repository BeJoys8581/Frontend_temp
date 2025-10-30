# main.py
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from fastapi import FastAPI, HTTPException, Request, Depends, status, Response
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse, HTMLResponse
from pydantic import BaseModel
import httpx
import json
import os
import asyncio

from models import User, ChatMessage
from routers.auth import get_current_user, create_access_token
from database import get_db, async_session
from sqlalchemy.ext.asyncio import AsyncSession

app = FastAPI()

@app.get("/initial_suggestions/{model_key}")
async def get_initial_suggestions(model_key: str):
    # This is a dummy implementation. In a real app, you might fetch these
    # from a database based on the model_key to provide tailored suggestions.
    suggestions = [
        {
            "icon": "fas fa-box-open",
            "title": "สอบถามเกี่ยวกับผลิตภัณฑ์",
            "desc": "ค้นหาข้อมูลบริการและแพ็คเกจต่างๆ ของ NT",
            "prompt": "ช่วยแนะนำผลิตภัณฑ์ของ NT หน่อย"
        },
        {
            "icon": "fas fa-tags",
            "title": "ตรวจสอบโปรโมชั่นล่าสุด",
            "desc": "ค้นหาโปรโมชั่น, ส่วนลด, และข้อเสนอพิเศษ",
            "prompt": "มีโปรโมชั่นอะไรน่าสนใจบ้างตอนนี้?"
        },
        {
            "icon": "fas fa-headset",
            "title": "ติดต่อฝ่ายสนับสนุน",
            "desc": "สอบถามปัญหาการใช้งานหรือต้องการติดต่อเจ้าหน้าที่",
            "prompt": "ฉันต้องการความช่วยเหลือเรื่อง..."
        }
    ]
    return JSONResponse(content=suggestions)

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # In production, restrict this to your frontend's domain
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Configuration ---
OPENWEBUI_API_URL = os.getenv("OPENWEBUI_API_URL", "http://localhost:3000/api/chat/completions")
OPENWEBUI_API_KEY = os.getenv("OPENWEBUI_API_KEY", "sk-93ef566609ac47b2995dfb0c5b691fef")
MODEL_CONFIG = {
    "webuidoc": {
        "collection_id": "7897941e-1ff4-4ce0-bba7-5a06f7225f07",
        "model_name": "promotion-flash",
        "display_name": "promotion-flash"
    }
}
DEFAULT_MODEL_CONFIG = {
    "collection_id": "7897941e-1ff4-4ce0-bba7-5a06f7225f07",
    "model_name": "promotion-flash"
}

# --- Pydantic Models ---
class ChatRequest(BaseModel):
    question: str
    session_id: int
    model: str

class GuestChatRequest(BaseModel):
    question: str

class SuggestionRequest(BaseModel):
    session_id: int
    model: str

# --- Helper Functions ---
async def save_message_to_db(session_id: int, sender: str, content: str):
    async with async_session() as db:
        message = ChatMessage(session_id=session_id, sender=sender, content=content)
        db.add(message)
        await db.commit()

# --- API Endpoints ---
@app.get("/")
def read_root(request: Request, user: User = Depends(get_current_user)):
    if user:
        return templates.TemplateResponse("main/index.html", {"request": request, "user": user, "models": MODEL_CONFIG})
    return templates.TemplateResponse("main/welcome.html", {"request": request})

@app.get("/welcome")
async def welcome_page(request: Request, user: User = Depends(get_current_user)):
    return templates.TemplateResponse("main/welcome.html", {"request": request, "user": user})

@app.post("/ask")
async def ask_openwebui_stream(req: ChatRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    # Save user message to DB
    await save_message_to_db(req.session_id, 'user', req.question)

    # Fetch previous messages for context
    previous_messages_query = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == req.session_id)
        .order_by(ChatMessage.timestamp)
    )
    previous_messages = previous_messages_query.scalars().all()

    # Prepare messages for the API
    # The API expects roles 'user' and 'assistant'
    api_messages = []
    for msg in previous_messages:
        # Map 'user' to 'user' and 'bot' to 'assistant'
        role = 'user' if msg.sender == 'user' else 'assistant'
        api_messages.append({"role": role, "content": msg.content})

    headers = {
        "Authorization": f"Bearer {OPENWEBUI_API_KEY}",
        "Content-Type": "application/json",
    }

    # Get the config for the selected model
    print(f"DEBUG: req.model = '{req.model}'")
    normalized_model_name = req.model.strip().lower()
    print(f"DEBUG: Normalized model name = '{normalized_model_name}'")
    config = MODEL_CONFIG.get(normalized_model_name, DEFAULT_MODEL_CONFIG)
    print(f"DEBUG: config used = {config}")
    collection_id = config["collection_id"].rstrip(',')
    print(f"DEBUG: Final collection_id before payload = '{collection_id}'")
    model_name = config["model_name"]

    payload = {
        "model": model_name,
        "messages": api_messages, # Include all historical messages
        "stream": True,
        "temperature": 0.7,
        "max_tokens": 4096,
        "top_p": 0.7,
        "top_k": 5,
        # "frequency_penalty": 0.2,
        # "presence_penalty": 0.1,
        "files": [{
            "type": "collection",
            "id": collection_id
        }]
    }

    async def stream_generator():
        full_response_content = ""
        try:
            print(f"\n--- Sending request to OpenWebUI API ---")
            print(f"URL: {OPENWEBUI_API_URL}")
            print(f"Headers: {headers}")
            print(f"Payload: {json.dumps(payload, indent=2)}")
            print(f"-----------------------------------------\n")

            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("POST", OPENWEBUI_API_URL, headers=headers, json=payload) as response:
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as e:
                        print(f"\n--- OpenWebUI API Error Response ---")
                        print(f"Status Code: {e.response.status_code}")
                        await e.response.aread()
                        error_body = e.response.text
                        print(f"Response Text: {error_body}")
                        print(f"------------------------------------\n")
                        yield f"ขออภัย, เกิดข้อผิดพลาดจาก API: {error_body}"
                        return

                    async for chunk in response.aiter_bytes():
                        if chunk:
                            try:
                                # Decode and process Server-Sent Events (SSE)
                                data_str = chunk.decode('utf-8')
                                if data_str.startswith('data: '):
                                    json_str = data_str[6:].strip()
                                    if json_str != "[DONE]":
                                        data = json.loads(json_str)
                                        content = data.get("choices", [{}])[0].get("delta", {}).get("content", "")
                                        if content:
                                            full_response_content += content
                                            yield content
                            except (json.JSONDecodeError, UnicodeDecodeError):
                                # Skip chunks that are not valid JSON or cannot be decoded
                                continue
        except httpx.RequestError as e:
            print(f"Error during API request: {e}")
            yield "ขออภัย, เกิดข้อผิดพลาดในการเชื่อมต่อกับโมเดล"
        finally:
            # Save the complete bot response to the database after the stream ends
            if full_response_content:
                asyncio.create_task(save_message_to_db(req.session_id, 'bot', full_response_content))

    return StreamingResponse(stream_generator(), media_type="text/plain")

@app.post("/ask_guest")
async def ask_guest_stream(req: GuestChatRequest):
    headers = {
        "Authorization": f"Bearer {OPENWEBUI_API_KEY}",
        "Content-Type": "application/json",
    }

    # Use DEFAULT_MODEL_CONFIG for guest chat
    config = DEFAULT_MODEL_CONFIG
    collection_id = config["collection_id"].rstrip(',')
    model_name = config["model_name"]

    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": req.question}],
        "stream": True,
        "temperature": 0.7,
        "max_tokens": 1024,
        "top_p": 0.7,
        "top_k": 5,
        "files": [{
            "type": "collection",
            "id": collection_id
        }]
    }

    async def stream_generator():
        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("POST", OPENWEBUI_API_URL, headers=headers, json=payload) as response:
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as e:
                        print(f"\n--- OpenWebUI API Error Response (Guest) ---")
                        print(f"Status Code: {e.response.status_code}")
                        await e.response.aread()
                        error_body = e.response.text
                        print(f"Response Text: {error_body}")
                        print(f"------------------------------------\n")
                        yield f"ขออภัย, เกิดข้อผิดพลาดจาก API: {error_body}"
                        return

                    async for chunk in response.aiter_bytes():
                        if chunk:
                            try:
                                data_str = chunk.decode('utf-8')
                                if data_str.startswith('data: '):
                                    json_str = data_str[6:].strip()
                                    if json_str != "[DONE]":
                                        data = json.loads(json_str)
                                        content = data.get("choices", [{}])[0].get("delta", {}).get("content", "")
                                        if content:
                                            yield content
                            except (json.JSONDecodeError, UnicodeDecodeError):
                                continue
        except httpx.RequestError as e:
            print(f"Error during guest API request: {e}")
            yield "ขออภัย, เกิดข้อผิดพลาดในการเชื่อมต่อกับโมเดล"

    return StreamingResponse(stream_generator(), media_type="text/plain")

@app.post("/get_suggestions")
async def get_suggestions(req: SuggestionRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    # Fetch last few messages for context
    previous_messages_query = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == req.session_id)
        .order_by(ChatMessage.timestamp.desc())
        .limit(5) # Get last 5 messages for context
    )
    previous_messages = previous_messages_query.scalars().all()
    previous_messages.reverse() # Reverse to get chronological order

    api_messages = []
    for msg in previous_messages:
        role = 'user' if msg.sender == 'user' else 'assistant'
        api_messages.append({"role": role, "content": msg.content})

    # Add a specific prompt for suggestions
    api_messages.append({"role": "user", "content": "Based on the conversation so far, provide 3 short and relevant follow-up questions or topics the user might be interested in. Respond only with a comma-separated list of these suggestions, without any other text or numbering."})

    headers = {
        "Authorization": f"Bearer {OPENWEBUI_API_KEY}",
        "Content-Type": "application/json",
    }

    config = MODEL_CONFIG.get(req.model.strip().lower(), DEFAULT_MODEL_CONFIG)
    collection_id = config["collection_id"].rstrip(',')
    model_name = config["model_name"]

    payload = {
        "model": model_name,
        "messages": api_messages,
        "stream": False, # We want a single response for suggestions
        "temperature": 0.7,
        "max_tokens": 100, # Suggestions should be short
        "top_p": 0.7,
        "top_k": 5,
        "files": [{
            "type": "collection",
            "id": collection_id
        }]
    }

    try:
        async with httpx.AsyncClient(timeout=None) as client:
            response = await client.post(OPENWEBUI_API_URL, headers=headers, json=payload)
            response.raise_for_status()
            response_data = response.json()
            print(f"DEBUG: Suggestions API response data = {response_data}") # Add log here

            suggestions_text = response_data.get("choices", [{}])[0].get("message", {}).get("content")
            
            # Handle case where suggestions_text might be None
            if suggestions_text:
                suggestions = [s.strip() for s in suggestions_text.split(',') if s.strip()][:3]
            else:
                suggestions = [] # Default to empty list if no content

            return JSONResponse(content=suggestions)

    except httpx.HTTPStatusError as e:
        print(f"\n--- OpenWebUI API Error Response (Suggestions) ---")
        print(f"Status Code: {e.response.status_code}")
        await e.response.aread()
        print(f"Response Text: {e.response.text}")
        print(f"------------------------------------\n")
        # Parse the error detail from OpenWebUI if available
        try:
            error_detail = e.response.json().get("detail", "Unknown error from AI model")
        except json.JSONDecodeError:
            error_detail = e.response.text or "Unknown error from AI model"

        # If it's a 400 from OpenWebUI, it's likely a client-side error (e.g., model not found)
        # So, return a 400 to the frontend, not a generic 500.
        if e.response.status_code == 400:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"AI model error: {error_detail}")
        else:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to get suggestions from AI model: {error_detail}")
    except httpx.RequestError as e:
        print(f"Error during suggestions API request: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to connect to AI model for suggestions: {e}")


@app.post("/auth/facebook")
async def auth_facebook(data: dict, response: Response, db: AsyncSession = Depends(get_db)):
    access_token = data.get("accessToken")
    if not access_token:
        raise HTTPException(status_code=400, detail="Access token is missing")

    # ตรวจสอบ token กับ Facebook Graph API
    async with httpx.AsyncClient() as client:
        fb_response = await client.get(
            f"https://graph.facebook.com/me?fields=id,name,email&access_token={access_token}"
        )
        fb_data = fb_response.json()

    if "error" in fb_data:
        raise HTTPException(status_code=401, detail="Invalid Facebook access token")

    facebook_id = fb_data["id"]
    name = fb_data["name"]
    email = fb_data.get("email")

    # --- ตรวจสอบ/สร้างผู้ใช้ในฐานข้อมูล ---
    result = await db.execute(select(User).where(User.facebook_id == facebook_id))
    user = result.scalar_one_or_none()

    if not user:
        # สร้างผู้ใช้ใหม่
        user = User(username=name, email=email, facebook_id=facebook_id)
        db.add(user)
        await db.commit()
        await db.refresh(user)

    # สร้าง Access Token
    jwt_token = create_access_token(data={"sub": user.username})

    # ตั้งค่าคุกกี้
    response.set_cookie(key="token", value=jwt_token, httponly=True)

    return {"message": "Login successful", "user_id": user.id, "name": user.username}


# --- Include Routers ---
from routers import auth as auth_router
from routers import chat as chat_router
from routers import guest_chat as guest_chat_router

app.include_router(auth_router.router)
app.include_router(chat_router.router)
app.include_router(guest_chat_router.router)

# --- Main Execution ---
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8009, reload=True)
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8009, reload=True)