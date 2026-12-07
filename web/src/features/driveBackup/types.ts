/**
 * Circle backups: Google Drive backup, export zips and imports (circle admins only).
 * The Google refresh token never reaches the browser.
 */

export type DriveBackupStatus =
	| "needs_folder"
	| "active"
	| "paused"
	| "reauth_required"
	| "connector_not_admin"
	| "folder_missing"
	| "drive_full";

export interface DriveRunCounts {
	posts?: number;
	uploaded?: number;
	updated?: number;
	skipped?: number;
	failed?: number;
}

/** Set when the server has a Picker API key and Cloud project number. */
export interface DrivePickerConfig {
	api_key: string;
	app_id: string;
	client_id: string;
}

export interface DisconnectedDriveBackup {
	/** False when the server has no Google OAuth client. */
	available: boolean;
	connected: false;
	picker: DrivePickerConfig | null;
}

/** GET /users/circles/<id>/backups/drive/ once an admin connected Drive. */
export interface ConnectedDriveBackup {
	available: boolean;
	connected: true;
	google_email: string;
	connected_by: { id: number; name: string } | null;
	/** Whether the signed-in admin is the one who connected it (the Google account is theirs). */
	is_connector: boolean;
	folder: { id: string; name: string } | null;
	status: DriveBackupStatus;
	/** A fixed code from the last run; empty when it went fine. */
	last_error: string;
	last_run_at: string | null;
	last_success_at: string | null;
	backed_up_posts: number;
	total_posts: number;
	running: { full: boolean; started_at: string; counts: DriveRunCounts } | null;
	picker: DrivePickerConfig | null;
}

export type DriveBackup = DisconnectedDriveBackup | ConnectedDriveBackup;

/** PUT /users/circles/<id>/backups/drive/folder/: exactly one of the two. */
export type DriveFolderInput = { folder_id: string } | { create_name: string };

export type BackupJobStatus =
	| "pending"
	| "running"
	| "ready"
	| "failed"
	| "expired";

export interface CircleExport {
	id: string;
	status: BackupJobStatus;
	error: string;
	post_count: number;
	file_size: number | null;
	created_at: string;
	finished_at: string | null;
	expires_at: string | null;
}

export interface CircleImport {
	id: string;
	status: BackupJobStatus;
	error: string;
	original_filename: string;
	counts: {
		posts?: number;
		skipped?: number;
		media?: number;
		missing_media?: number;
		comments?: number;
		reactions?: number;
		reassigned?: number;
	};
	created_at: string;
	finished_at: string | null;
}
