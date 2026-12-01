from fastapi import HTTPException, status
from app.schemas import SNoteCreate, SNoteContentUpdate, SNoteTitleUpdate
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from app.models import Note, Image
from sqlalchemy import select
from datetime import datetime, timezone
from app.services.storage_serv import storage


async def validate_json(data, db, user_id):
    if data.title == "":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No title provided")

    for item in data.content:
        if item["type"] not in ["paragraph", "image"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Wrong json content headers")
        if item["type"] == 'image':
            if item.get("id") is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No image id")
            else:
                statement = await db.execute(select(Note).where(Note.user_id == user_id))
                notes_ids = [note.id for note in statement.scalars().all()]
                statement = await db.execute(
                    select(Image).where(Image.id == int(item.get("id"), Image.note_id in notes_ids)))
                image = statement.scalar_one_or_none()
                if image is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found by its id")
        if item["type"] == "paragraph" and (item.get("value") is None):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No paragraph content")


async def create_note_serv(data: SNoteCreate, db: AsyncSession, user_id: int) -> Note:
    await validate_json(data, db, user_id)

    new_note = Note(
        title=data.title,
        content=data.content,
        version=1,
        user_id=user_id,
    )

    db.add(new_note)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(new_note)

    return new_note


async def all_notes_serv(db: AsyncSession, user_id: int):
    result = await db.execute(select(Note).where(Note.user_id == user_id))
    return result.scalars().all()


async def check_image_accessibility(image_id: int, note_id: int, db: AsyncSession, user_id: int):
    statement = await db.execute(
        select(Image).where(Image.id == image_id, Image.note_id == note_id, Note.user_id == user_id))
    image = statement.scalar_one_or_none()

    if image is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    if not await storage.file_exists(image.object_key):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    return image


async def note_by_id_serv(db: AsyncSession, note_id: int, user_id: int):
    result = await db.execute(select(Note).where(Note.id == note_id, Note.user_id == user_id))
    note = result.scalar_one_or_none()

    if note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    for item in note.content:
        if item.get("type") == "image":
            image = await check_image_accessibility(int(item["id"]), note_id, db, user_id)
            item["url"] = await storage.generate_load_presigned_url(image.object_key)

    flag_modified(note, "content")

    return note


async def check_note_accessibility(note_id: int, db: AsyncSession, user_id: int):
    res = await db.execute(select(Note).where(Note.id == note_id, Note.user_id == user_id))
    db_note = res.scalar_one_or_none()

    if db_note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    return db_note


async def check_version(version: int, note_id: int, db: AsyncSession):
    res = await db.execute(select(Note).where(Note.id == note_id, Note.version == version))
    db_note = res.scalar_one_or_none()

    if db_note is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has been modified")

    return db_note


async def change_title_serv(data: SNoteTitleUpdate, note_id: int, db: AsyncSession, user_id: int):
    await check_note_accessibility(note_id, db, user_id)
    db_note = await check_version(data.version, note_id, db)

    db_note.title = data.title
    db_note.updated_at = datetime.now(timezone.utc)
    db_note.version += 1

    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(db_note)
    return db_note


# TODO: сделать валидацию json'а при обновлении
async def update_content_serv(data, note_id: int, db: AsyncSession, user_id: int):
    await check_note_accessibility(note_id, db, user_id)

    db_note = await check_version(data.version, note_id, db)
    db_note.content = data.content
    db_note.updated_at = datetime.now(timezone.utc)
    db_note.version += 1

    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(db_note)
    return db_note


async def delete_note_serv(note_id: int, db: AsyncSession, user_id: int):
    note = await check_note_accessibility(note_id, db, user_id)

    statement = await db.execute(select(Image).where(Image.note_id == note.id))
    images = statement.scalars().all()
    object_keys = [item.object_key for item in images]

    for image in images:
        await db.delete(image)

    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    for obj_key in object_keys:
        await storage.delete_file(obj_key)

    return {"message": "success"}
