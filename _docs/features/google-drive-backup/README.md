# Google Drive backup, export and import

Circle admins can back a circle up to Google Drive and download it as a zip. Importing such a zip
into a circle is built but switched off (see [Import](#import-switched-off)). Code:
`mysite/backups/` (API in `views/`, the actions behind it in `services.py`, sync, format),
`web/src/features/driveBackup/` (the Drive card and the `/drive/callback` route) and
`web/src/features/circleExport/` (the export card).

## What an admin sees

- **Google Drive backup** card: *Connect Google Drive* opens Google's consent screen (same Google
  OAuth client as sign-in). After Google sends the admin back to `/drive/callback`, the backup
  goes in a "Circles backup" folder at the top of their Drive and the first full backup starts
  right away. Another circle connected with the same Google account shares that folder (each
  circle has its own subfolder); a "Circles backup" folder this app made before is reused. Only
  when Drive refuses to make the folder does the card ask the admin to pick or name one. The card
  then shows progress, the last backup time, *Back up now*, a pause switch, *Rename folder*
  (renames it in Drive, nothing is copied again), *Change folder* (moves the backup to another
  folder with a fresh full copy) and *Disconnect*.
- **Export** card: *Export circle* builds a zip in the background (downloadable for
  `CIRCLE_EXPORT_TTL_DAYS`). With import switched on, the card becomes *Export and import* and
  adds *Import a zip*.

## The backup format (Drive folder and zip are the same)

```
<chosen folder>/<circle name>/          (in the zip: <circle name>/)
  circle.json                           format, version, circle, members, people (child, member,
                                        pet or other)
  2026/
    2026-12-07 First steps (3f2a9c1e)/  date, title, first 8 chars of the post id
      post.json                         text, dates, author, visibility, milestone details,
                                        tags, people, media list, threaded comments, reactions
      01 IMG_1234.jpg                   original photos and videos
```

`archive.FORMAT_VERSION` is 1. The importer refuses a newer version.

## How the backup runs

- Runs on the `backups` Celery queue with their own time limits (the global 30s/40s would kill
  uploads). One run per circle at a time, enforced by a database constraint, so the beat,
  *Back up now* and resuming can't start two. A run works `DRIVE_BACKUP_RUN_BUDGET_SECONDS` and
  then queues its continuation. A run with no progress for 6 hours is treated as dead; a long
  first backup that keeps making progress is not.
- Choosing another folder stops the running backup (`superseded`) and starts a full one into the
  new folder. Disconnecting or pausing stops a running backup before its next batch of posts.
- **Full** runs (first backup, nightly at 02:30) check every post. **Incremental** runs (beat,
  every 15 minutes) take posts edited, given new or edited comments, new reactions, new photos or
  new people tags since the last successful run. When no full run has finished in the last 23
  hours (the nightly one collided with a running backup, or failed), the next scheduled run is a
  full one instead. Removed comments and reactions, a changed reaction and an edited
  photo caption leave no timestamp, so they reach Drive with the nightly run. The Tinybeans
  journal import writes straight to the database, so this scan (not a view hook) is what picks it
  up.
- `DriveBackupItem` remembers every Drive file/folder made, so unchanged posts cost no Drive calls;
  `post.json` is rewritten only when its hash changes; a renamed or re-dated post's folder is
  renamed or moved, not copied.
- **Deleting a post or photo in Circles leaves its backup in Drive.** The card's "posts backed
  up" count only counts posts still in the circle.
- The circle folder made again mid-run (deleted in Drive) restarts the run from the first post,
  so posts already done in the old folder are copied too.
- A post folder deleted in Drive is made again; the circle folder deleted in Drive starts a full
  copy; the chosen folder deleted stops the backup (`folder_missing`).
- Stops and shows a status when Google access is revoked/expired (`reauth_required`), the Drive is
  full (`drive_full`), or the admin who connected it is no longer a circle admin
  (`connector_not_admin`). Rate limits and Google outages retry with backoff
  (1, 5, 15, 30, 60 minutes).

## Security

- Consent asks for `openid email drive.file` with `access_type=offline`. `drive.file` limits the app
  to files it creates or the admin picks, and is not a restricted scope.
- The refresh token and the PKCE verifier are Fernet-encrypted with `TWOFA_ENCRYPTION_KEY`; neither
  is ever returned by the API. The Picker gets a short-lived access token, and only the admin whose
  Google account it is can ask for one.
- The connect state is single use, bound to the admin and circle, and expires with
  `OAUTH_STATE_EXPIRATION`.
- Disconnect revokes the grant at Google unless another circle backs up to the same Google
  account (revoking would cut that one off too).

## Setup

1. **Google Cloud console**, on the OAuth client that sign-in already uses:
   - Enable the **Google Drive API** (and the **Google Picker API** for folder picking).
   - OAuth consent screen: add the `.../auth/drive.file` scope.
   - Authorized redirect URIs: add `<site origin>/drive/callback` for each origin, e.g.
     `https://circles.lmerza.com/drive/callback`.
   - Publishing status: while the app is in **Testing**, Google expires refresh tokens after
     7 days, so scheduled backups would stop with `reauth_required` every week. Move it to
     **In production** for unattended backups.
2. **Environment** (all optional):

   | Variable | Default | |
   |---|---|---|
   | `GOOGLE_DRIVE_REDIRECT_URIS` | `<origin>/drive/callback` for each origin in `OAUTH_ALLOWED_REDIRECT_URIS` | comma-separated |
   | `GOOGLE_PICKER_API_KEY` | empty | browser API key restricted to the Picker API; with the next, enables "Choose a folder in Drive" |
   | `GOOGLE_CLOUD_PROJECT_NUMBER` | empty | the Cloud project's number (Picker `appId`) |
   | `DRIVE_BACKUP_RUN_BUDGET_SECONDS` | 900 | |
   | `DRIVE_UPLOAD_CHUNK_BYTES` | 8 MiB | resumable upload chunk |
   | `CIRCLE_EXPORT_TTL_DAYS` | 7 | |
   | `CIRCLE_IMPORT_MAX_BYTES` | 5 GiB | the prod image's nginx `client_max_body_size` caps uploads separately |
   | `CIRCLE_IMPORT_ENABLED` | off | `true` switches import on (see below) |

3. Run migrations (`backups/0001_initial`). Workers without `-Q` already consume the new `backups`
   queue.

## Exports and imports that never finish

An export or import whose worker died (a restart mid-job) would otherwise block the next one
forever. One with no progress for 4 hours is marked failed (`stale`): when the next one is asked
for, when the export list loads, and by the nightly cleanup. One that can't be queued (broker
down) is marked failed (`queue_unavailable`) right away instead of waiting.

## Import (switched off)

Import is built and tested but off until two gaps are closed; with it off the import endpoint
answers 404 and the card offers export only. Set `CIRCLE_IMPORT_ENABLED=true` to switch it on.

- **Children aren't created.** A child in `circle.json` with no child of that name in the target
  circle comes across as a name-only person, without the child profile.
- **Author emails are trusted.** The zip says who wrote each post; an admin could hand-edit a zip
  to post as any member of their circle.

### Import rules

## Import rules

- Posts already imported from the same exported circle are skipped (`ImportedKeep`), so an import
  that stopped can simply be run again. Posts still in the circle are skipped too, so importing a
  circle's own export restores only what was deleted.
- Authors are matched to the circle's members by email. Posts and comments by anyone else are
  attributed to the importing admin with "(Originally posted by …)" appended; their reactions are
  dropped.
- Every person in `circle.json` comes across, tagged or not: an existing person with the same
  name, else the circle's child, member or pet with that name, else a name-only person. Tagging a
  child also links the child to the post, as tagging in the app does.
- Milestone details (type, child by name, age, notes) and visibility come back with the post.
  Dates are kept; nobody is notified. Photos get thumbnails through the usual
  `generate_image_sizes` task.
- Photos and videos a post lists but the zip doesn't hold are skipped and counted
  (`missing_media`); the card says how many.
- One export and one import at a time per circle (database constraint).
- Media files are stored under fresh keys (not content-hash keys), so deleting one copy never
  removes another post's file.
