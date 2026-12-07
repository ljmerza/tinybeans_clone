import { apiClient as authApi } from "@/features/auth/api/authClient";

import type {
	CircleExport,
	CircleImport,
	ConnectedDriveBackup,
	DriveBackup,
	DriveBackupStatus,
	DriveFolderInput,
} from "../types";

const backupsPath = (circleId: number | string) =>
	`/users/circles/${circleId}/backups`;

/** Circle admins only; the API refuses anyone else. */
export const driveBackupServices = {
	getDrive(circleId: number | string) {
		return authApi.get<DriveBackup>(`${backupsPath(circleId)}/drive/`);
	},

	/** Google's consent URL; the browser goes there next. */
	startConnect(circleId: number | string, redirectUri: string) {
		return authApi.post<{ auth_url: string }>(
			`${backupsPath(circleId)}/drive/connect/`,
			{ redirect_uri: redirectUri },
		);
	},

	/** Google sent the admin back with these; the API finishes connecting. */
	finishConnect(code: string, state: string) {
		return authApi.post<{ circle_id: number; status: DriveBackupStatus }>(
			"/users/backups/drive/callback/",
			{ code, state },
		);
	},

	chooseFolder(circleId: number | string, input: DriveFolderInput) {
		// The client has no put helper; the API takes PUT only.
		return authApi.request<ConnectedDriveBackup>(
			`${backupsPath(circleId)}/drive/folder/`,
			{ method: "PUT", body: JSON.stringify(input) },
		);
	},

	setPaused(circleId: number | string, paused: boolean) {
		return authApi.request<ConnectedDriveBackup>(
			`${backupsPath(circleId)}/drive/`,
			{ method: "PUT", body: JSON.stringify({ paused }) },
		);
	},

	syncNow(circleId: number | string) {
		return authApi.post<{ queued: true }>(
			`${backupsPath(circleId)}/drive/sync/`,
		);
	},

	/** A short-lived Google token for the folder picker (the admin who connected only). */
	pickerToken(circleId: number | string) {
		return authApi.post<{ access_token: string }>(
			`${backupsPath(circleId)}/drive/picker-token/`,
		);
	},

	disconnect(circleId: number | string) {
		return authApi.delete<void>(`${backupsPath(circleId)}/drive/`);
	},

	listExports(circleId: number | string) {
		return authApi.get<{ results: CircleExport[] }>(
			`${backupsPath(circleId)}/exports/`,
		);
	},

	startExport(circleId: number | string) {
		return authApi.post<CircleExport>(`${backupsPath(circleId)}/exports/`);
	},

	exportDownloadUrl(circleId: number | string, exportId: string) {
		return authApi.get<{ url: string }>(
			`${backupsPath(circleId)}/exports/${exportId}/download/`,
		);
	},

	listImports(circleId: number | string) {
		return authApi.get<{ results: CircleImport[] }>(
			`${backupsPath(circleId)}/imports/`,
		);
	},

	startImport(circleId: number | string, file: File) {
		const body = new FormData();
		body.append("file", file);
		return authApi.request<CircleImport>(`${backupsPath(circleId)}/imports/`, {
			method: "POST",
			body,
		});
	},
};
