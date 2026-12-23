from motor.motor_asyncio import AsyncIOMotorClient
from app.config import MONGODB_URI
from pymongo import ASCENDING
import logging

logger = logging.getLogger(__name__)
client: AsyncIOMotorClient = None
db = None
_questions_cache_ttl_index_ensured = False


# Match the queries that run on every question or page load.
LOOKUP_INDEXES = {
    "student_states": [("student_id", "course_id")],
    "student_session_history": [("session_id",), ("student_id", "course_id", "started_at")],
    "course_content": [("course_id", "active")],
    "question_bank": [("course_id", "topic", "difficulty", "lecture_key", "version"), ("course_id", "question_hash")],
    "question_reports": [("question_id", "resolved")],
    "seen_questions": [("student_id", "course_id", "topic")],
}


async def ensure_indexes():
    """Create any missing index. Safe to run on every start; it never changes data."""
    await ensure_questions_cache_ttl_index()
    for collection, indexes in LOOKUP_INDEXES.items():
        for fields in indexes:
            await db[collection].create_index([(field, ASCENDING) for field in fields])


async def ensure_questions_cache_ttl_index():
    """questions_cache was replaced by question_bank. This lets its last questions expire."""
    global _questions_cache_ttl_index_ensured

    if _questions_cache_ttl_index_ensured or db is None:
        return

    await db.questions_cache.create_index(
        [("expires_at", ASCENDING)],
        name="questions_cache_expires_at_ttl",
        expireAfterSeconds=0,
    )
    _questions_cache_ttl_index_ensured = True
    logger.info("[CACHE] TTL index ensured")

async def connect_db():
    global client, db
    client = AsyncIOMotorClient(MONGODB_URI)
    db = client.adaptive_quiz
    await ensure_indexes()
    print("✅ Connected to MongoDB")

async def close_db():
    global client
    if client:
        client.close()
        print("🔌 MongoDB connection closed")

def get_db():
    return db
