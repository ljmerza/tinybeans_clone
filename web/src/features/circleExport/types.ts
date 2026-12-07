/** Export zips of a circle, and imports of them (circle admins only). */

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

/** GET /users/circles/<id>/backups/imports/; `enabled: false` while import is switched off. */
export interface CircleImportList {
	enabled: boolean;
	results: CircleImport[];
}
