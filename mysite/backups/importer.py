"""Read an export zip (the backup format, see ``archive``) into a circle.

* Posts already imported from the same exported circle are skipped, so the
  same zip can be imported again after a failure. So are posts still in the
  circle: restoring a circle's own export brings back only what was deleted.
* Authors are matched to the circle's members by email. Posts and comments by
  anyone else are attributed to the admin importing, with "(Originally posted
  by …)" added to the text; their reactions are dropped (one per member).
* People (tagged or not) reuse the circle's person with that name, else the
  circle's child, member or pet with that name, else a name-only person.
  Posts get their child links back, as when tagging in the app.
* Milestone details and visibility come back with the post. Dates are kept.
  Nobody is notified.
* Photos and videos the zip lists but doesn't hold are counted as missing.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import posixpath
import uuid
import zipfile
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from mysite.circles.models import CircleMembership
from mysite.keeps.models import (
    Keep,
    KeepComment,
    KeepMedia,
    KeepPerson,
    KeepReaction,
    Milestone,
    MilestoneType,
    Person,
    PersonKind,
)
from mysite.keeps.models.keep import KeepType
from mysite.keeps.people import clip_name
from mysite.keeps.storage import get_storage_backend

from . import archive, media_io
from .models import CircleImport, ImportedKeep, JobStatus

logger = logging.getLogger(__name__)

REACTION_TYPES = {choice for choice, _ in KeepReaction.REACTION_CHOICES}
MEDIA_TYPES = {"photo", "video"}


class ImportFormatError(Exception):
    """Not a Circles backup this version can read. ``code`` is a fixed string."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _parse_datetime(value, default=None):
    if not value:
        return default or timezone.now()
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return default or timezone.now()
    return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)


def _read_json(bundle: zipfile.ZipFile, name: str) -> dict:
    try:
        document = json.loads(bundle.read(name).decode("utf-8"))
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise ImportFormatError("bad_json") from exc
    if not isinstance(document, dict):
        raise ImportFormatError("bad_json")
    return document


def find_manifest(bundle: zipfile.ZipFile) -> tuple[str, dict]:
    """The folder the backup sits in inside the zip (``""`` or ``"Name/"``) and its circle.json."""
    candidates = [
        name for name in bundle.namelist() if posixpath.basename(name) == archive.CIRCLE_FILE and name.count("/") <= 1
    ]
    if not candidates:
        raise ImportFormatError("not_a_backup")
    name = min(candidates, key=lambda n: n.count("/"))
    document = _read_json(bundle, name)
    if document.get("format") != archive.FORMAT_NAME:
        raise ImportFormatError("not_a_backup")
    if not isinstance(document.get("version"), int) or document["version"] > archive.FORMAT_VERSION:
        raise ImportFormatError("newer_version")
    return name[: -len(archive.CIRCLE_FILE)], document


class CircleImporter:
    def __init__(self, circle_import: CircleImport):
        self.job = circle_import
        self.circle = circle_import.circle
        self.importer = circle_import.requested_by
        self.members = {
            m.user.email.lower(): m.user
            for m in CircleMembership.objects.filter(circle=self.circle).select_related("user")
        }
        self.people = {p.name.lower(): p for p in Person.objects.filter(circle=self.circle)}
        self.person_kinds: dict[str, str] = {}
        self.children = {c.display_name.lower(): c for c in self.circle.children.all()}
        self.pets = {p.name.lower(): p for p in self.circle.pets.all()}
        self.member_names = {user.display_name.lower(): user for user in self.members.values()}
        self.counts = {
            "posts": 0,
            "skipped": 0,
            "media": 0,
            "missing_media": 0,
            "comments": 0,
            "reactions": 0,
            "reassigned": 0,
        }
        self.photos_to_size: list[int] = []

    def _member(self, author) -> object | None:
        if isinstance(author, dict) and author.get("email"):
            return self.members.get(str(author["email"]).lower())
        return None

    def _author_and_note(self, author) -> tuple[object, str]:
        """The local user to attribute to, and a note to add when it isn't the original author."""
        member = self._member(author)
        if member is not None:
            return member, ""
        self.counts["reassigned"] += 1
        name = author.get("name") if isinstance(author, dict) else ""
        return self.importer, f"\n\n(Originally posted by {name})" if name else ""

    def _person(self, name: str, kind: str | None = None) -> Person:
        """The circle's person for an exported name: by name, else by the child, member or pet it was."""
        key = name.lower()
        person = self.people.get(key)
        if person is not None:
            return person
        kind = kind or self.person_kinds.get(key)
        link = {}
        if kind == PersonKind.CHILD and key in self.children:
            link = {"child": self.children[key]}
        elif kind == PersonKind.MEMBER and key in self.member_names:
            link = {"user": self.member_names[key]}
        elif kind == PersonKind.PET and key in self.pets:
            link = {"pet": self.pets[key]}
        if link:
            person, _ = Person.objects.get_or_create(circle=self.circle, **link, defaults={"name": clip_name(name)})
        else:
            person = Person.objects.create(circle=self.circle, name=clip_name(name), created_by=self.importer)
        self.people[key] = person
        return person

    def import_people(self, manifest: dict) -> None:
        """Every person in circle.json, tagged on a post or not."""
        for entry in manifest.get("people") or []:
            name = str((entry or {}).get("name") or "").strip()
            if not name:
                continue
            self.person_kinds[name.lower()] = str(entry.get("kind") or "")
            self._person(name)

    def _already_here(self, source_circle: str, source_id: str) -> bool:
        """Imported before, or the very post (a circle's own export coming back)."""
        if ImportedKeep.objects.filter(
            circle=self.circle, source_circle=source_circle, source_keep_id=source_id
        ).exists():
            return True
        try:
            keep_id = uuid.UUID(source_id)
        except ValueError:
            return False
        return Keep.objects.filter(circle=self.circle, id=keep_id).exists()

    def _milestone(self, keep: Keep, data) -> None:
        if not isinstance(data, dict):
            return
        child_name = str(data.get("child") or "").lower()
        Milestone.objects.create(
            keep=keep,
            milestone_type=data.get("type") if data.get("type") in MilestoneType.values else MilestoneType.OTHER,
            child_profile=self.children.get(child_name) if child_name else None,
            age_at_milestone=str(data.get("age") or "")[:50],
            notes=str(data.get("notes") or ""),
            is_first_time=bool(data.get("is_first_time", True)),
        )

    def _store_media(self, bundle: zipfile.ZipFile, member_name: str, filename: str, content_type: str) -> str:
        """Copy one file out of the zip into storage under a fresh key; returns the key."""
        storage = get_storage_backend()
        # A fresh key, never the content-hash one: two posts sharing a stored file
        # would lose it when either is deleted.
        key = storage.generate_storage_key(filename)
        suffix = os.path.splitext(filename)[1]
        with media_io.temp_path(suffix) as path:
            with bundle.open(member_name) as source, open(path, "wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    target.write(chunk)
            media_io.upload_path(path, key, content_type)
        return key

    def import_post(self, bundle: zipfile.ZipFile, post_path: str, source_circle: str) -> None:
        document = _read_json(bundle, post_path)
        source_id = str(document.get("id") or "")
        if not source_id or document.get("format") != archive.FORMAT_NAME:
            raise ImportFormatError("bad_post")
        if self._already_here(source_circle, source_id):
            self.counts["skipped"] += 1
            return
        folder = posixpath.dirname(post_path)
        names = set(bundle.namelist())

        # Media goes to storage first, outside the transaction (it can be large).
        stored = []
        for order, entry in enumerate(document.get("media") or []):
            member_name = f"{folder}/{entry.get('file', '')}"
            if not entry.get("file") or member_name not in names:
                # The backup lists it but doesn't hold it (it was missing when backed up).
                self.counts["missing_media"] += 1
                continue
            filename = entry.get("original_filename") or entry["file"]
            content_type = entry.get("content_type") or "application/octet-stream"
            key = self._store_media(bundle, member_name, filename, content_type)
            stored.append((order, entry, key, filename, content_type))

        author, note = self._author_and_note(document.get("author"))
        keep_type = document.get("type") if document.get("type") in KeepType.values else KeepType.NOTE
        if stored and keep_type == KeepType.NOTE:
            keep_type = KeepType.MEDIA
        date_of_memory = _parse_datetime(document.get("date_of_memory"))
        tags = [str(tag) for tag in document.get("tags") or [] if str(tag).strip()]
        with transaction.atomic():
            keep = Keep.objects.create(
                circle=self.circle,
                created_by=author,
                keep_type=keep_type,
                title=str(document.get("title") or "")[:255],
                description=str(document.get("description") or "") + note,
                date_of_memory=date_of_memory,
                created_at=_parse_datetime(document.get("created_at"), date_of_memory),
                is_public=document.get("is_public") is not False,
                tags=",".join(tags)[:500],
            )
            self._milestone(keep, document.get("milestone"))
            media_by_file = {}
            for order, entry, key, filename, content_type in stored:
                media_type = entry.get("type") if entry.get("type") in MEDIA_TYPES else "photo"
                media = KeepMedia.objects.create(
                    keep=keep,
                    media_type=media_type,
                    caption=str(entry.get("caption") or "")[:500],
                    upload_order=order,
                    storage_key_original=key,
                    file_size=entry.get("size") if isinstance(entry.get("size"), int) else None,
                    original_filename=filename[:255],
                    content_type=content_type[:100],
                    width=entry.get("width") if isinstance(entry.get("width"), int) else None,
                    height=entry.get("height") if isinstance(entry.get("height"), int) else None,
                )
                media_by_file[entry.get("file")] = media
                if media_type == "photo":
                    self.photos_to_size.append(media.id)
                self.counts["media"] += 1

            tagged = []
            for tag in document.get("people") or []:
                name = str((tag or {}).get("name") or "").strip()
                if not name:
                    continue
                person = self._person(name)
                KeepPerson.objects.get_or_create(
                    keep=keep,
                    person=person,
                    defaults={"media": media_by_file.get(tag.get("media_file")), "added_by": self.importer},
                )
                tagged.append(person)
            # As ``keeps.people.set_keep_people`` does: a tagged child is also linked to the post.
            child_ids = {person.child_id for person in tagged if person.child_id}
            if child_ids:
                keep.children.set(child_ids)

            comments_by_source = {}
            for entry in document.get("comments") or []:
                text = str(entry.get("text") or "")
                if not text.strip():
                    continue
                user, comment_note = self._author_and_note(entry.get("author"))
                comment = KeepComment.objects.create(
                    keep=keep,
                    user=user,
                    parent=comments_by_source.get(entry.get("parent_id")),
                    comment=text + comment_note,
                    created_at=_parse_datetime(entry.get("created_at"), keep.created_at),
                )
                comments_by_source[entry.get("id")] = comment
                self.counts["comments"] += 1

            for entry in document.get("reactions") or []:
                user = self._member(entry.get("author"))
                reaction_type = entry.get("type") if entry.get("type") in REACTION_TYPES else "like"
                if user is None:
                    continue
                _, created = KeepReaction.objects.get_or_create(
                    keep=keep, user=user, defaults={"reaction_type": reaction_type}
                )
                self.counts["reactions"] += created

            ImportedKeep.objects.create(
                circle=self.circle, source_circle=source_circle, source_keep_id=source_id, keep=keep
            )
        self.counts["posts"] += 1

    def run(self, path: str) -> None:
        try:
            bundle = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ImportFormatError("bad_zip") from exc
        with bundle:
            prefix, manifest = find_manifest(bundle)
            source_circle = str((manifest.get("circle") or {}).get("id") or "")
            self.import_people(manifest)
            post_paths = sorted(
                name
                for name in bundle.namelist()
                if name.startswith(prefix) and posixpath.basename(name) == archive.POST_FILE
            )
            for post_path in post_paths:
                self.import_post(bundle, post_path, source_circle)
                self.job.counts = self.counts
                self.job.save(update_fields=["counts"])


def run(import_id) -> None:
    """Import the parked zip, then remove it. Marks the job ready or failed."""
    from mysite.keeps.tasks import generate_image_sizes

    job = CircleImport.objects.select_related("circle", "requested_by").get(pk=import_id)
    if job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
        return
    job.status = JobStatus.RUNNING
    job.save(update_fields=["status"])
    importer = CircleImporter(job)
    error = ""
    try:
        importer.run(job.temp_path)
    except ImportFormatError as exc:
        error = exc.code
    except Exception:
        logger.exception("Import %s into circle %s failed", job.pk, job.circle_id)
        error = "import_failed"
    finally:
        if job.temp_path:
            with contextlib.suppress(FileNotFoundError):
                os.remove(job.temp_path)
    for media_id in importer.photos_to_size:
        generate_image_sizes.delay(media_id)
    job.counts = importer.counts
    job.status = JobStatus.FAILED if error else JobStatus.READY
    job.error = error
    job.temp_path = ""
    job.finished_at = timezone.now()
    job.save(update_fields=["counts", "status", "error", "temp_path", "finished_at"])
