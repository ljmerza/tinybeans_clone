"""The circle backup format, shared by the Drive backup, the export zip and the import.

A backup is a folder (or a zip of one)::

    circle.json                                  format, version, circle name, members, people (and what
                                                 each is: child, member, pet or other)
    2026/
      2026-12-07 First steps (3f2a9c1e)/         one folder per post: date, title, short id
        post.json                                text, date, author, visibility, milestone, tags,
                                                 people, media list, comments (threaded), reactions
        01 IMG_1234.jpg                          the original photos and videos
        02 clip.mp4

Everything a person would want to read is a plain file; ``post.json`` and
``circle.json`` carry enough to import the backup back into a circle.
Nothing here touches Drive or storage.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Prefetch
from django.utils import timezone

from mysite.keeps.models import Keep, KeepComment, KeepMedia, KeepPerson, KeepReaction

FORMAT_NAME = "circles-backup"
FORMAT_VERSION = 1
CIRCLE_FILE = "circle.json"
POST_FILE = "post.json"
JSON_MIME = "application/json"

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SPACES = re.compile(r"\s+")


def safe_name(text: str, max_length: int = 80, fallback: str = "Untitled") -> str:
    """A file or folder name that works in Drive, zips, Windows and macOS."""
    text = unicodedata.normalize("NFC", text or "")
    text = _SPACES.sub(" ", _UNSAFE.sub(" ", text)).strip(" .")
    if len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    return text or fallback


def person_payload(user) -> dict | None:
    if user is None:
        return None
    return {"name": user.display_name, "email": user.email}


def post_year_and_folder(keep: Keep) -> tuple[str, str]:
    """``("2026", "2026-12-07 First steps (3f2a9c1e)")``; the date is the memory's local date."""
    day = timezone.localtime(keep.date_of_memory).date()
    title = keep.title or (keep.description.splitlines()[0] if keep.description else "") or "Post"
    return f"{day:%Y}", f"{day:%Y-%m-%d} {safe_name(title, 60, 'Post')} ({str(keep.id)[:8]})"


def media_file_names(media_files) -> dict[int, str]:
    """KeepMedia id -> file name in the post folder: ``01 IMG_1234.jpg``, unique within the post."""
    names: dict[int, str] = {}
    used: set[str] = set()
    for position, media in enumerate(media_files, start=1):
        base = safe_name(media.original_filename, 100, f"{media.media_type}-{media.id}")
        name = f"{position:02d} {base}"
        if name.lower() in used:
            stem, dot, ext = base.rpartition(".")
            name = f"{position:02d} {stem or base} ({media.id}){dot}{ext}" if dot else f"{name} ({media.id})"
        used.add(name.lower())
        names[media.id] = name
    return names


def keeps_with_everything(queryset):
    """Prefetch what ``post_document`` reads, so a post costs a fixed number of queries."""
    return queryset.select_related("created_by", "milestone__child_profile").prefetch_related(
        Prefetch("media_files", queryset=KeepMedia.objects.order_by("upload_order", "created_at", "id")),
        Prefetch("comments", queryset=KeepComment.objects.select_related("user").order_by("created_at", "id")),
        Prefetch("reactions", queryset=KeepReaction.objects.select_related("user").order_by("created_at", "id")),
        Prefetch("person_tags", queryset=KeepPerson.objects.select_related("person", "media").order_by("id")),
    )


def post_document(keep: Keep, names: dict[int, str] | None = None) -> dict:
    """Everything about one post except the media bytes. ``names`` from ``media_file_names``."""
    media_files = list(keep.media_files.all())
    names = names if names is not None else media_file_names(media_files)
    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "id": str(keep.id),
        "type": keep.keep_type,
        "title": keep.title,
        "description": keep.description,
        "date_of_memory": keep.date_of_memory.isoformat(),
        "created_at": keep.created_at.isoformat(),
        "author": person_payload(keep.created_by),
        "is_public": keep.is_public,
        "milestone": milestone_payload(keep),
        "tags": keep.tag_list,
        "people": [
            {
                "name": tag.person.name,
                "media_file": names.get(tag.media_id) if tag.media_id else None,
            }
            for tag in keep.person_tags.all()
        ],
        "media": [
            {
                "file": names[media.id],
                "type": media.media_type,
                "caption": media.caption,
                "content_type": media.content_type,
                "original_filename": media.original_filename,
                "size": media.file_size,
                "width": media.width,
                "height": media.height,
            }
            for media in media_files
        ],
        "comments": [
            {
                "id": comment.id,
                "parent_id": comment.parent_id,
                "author": person_payload(comment.user),
                "text": comment.comment,
                "created_at": comment.created_at.isoformat(),
            }
            for comment in keep.comments.all()
        ],
        "reactions": [
            {"author": person_payload(reaction.user), "type": reaction.reaction_type}
            for reaction in keep.reactions.all()
        ],
    }


def milestone_payload(keep: Keep) -> dict | None:
    try:
        milestone = keep.milestone
    except ObjectDoesNotExist:
        return None
    return {
        "type": milestone.milestone_type,
        "child": milestone.child_profile.display_name if milestone.child_profile else None,
        "age": milestone.age_at_milestone,
        "notes": milestone.notes,
        "is_first_time": milestone.is_first_time,
    }


def circle_document(circle) -> dict:
    """The backup's top file: what it is, which circle, who is in it and who can be tagged."""
    memberships = circle.memberships.select_related("user").order_by("user__email")
    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "circle": {"id": str(circle.id), "name": circle.name, "slug": circle.slug},
        "members": [{**person_payload(m.user), "role": m.role} for m in memberships],
        "people": [{"name": person.name, "kind": person.kind} for person in circle.people.order_by("name", "id")],
    }


def dumps(document: dict) -> bytes:
    return json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8")


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
