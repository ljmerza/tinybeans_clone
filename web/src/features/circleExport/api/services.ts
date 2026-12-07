import { apiClient as authApi } from "@/features/auth/api/authClient";

import type { CircleExport, CircleImport, CircleImportList } from "../types";

const backupsPath = (circleId: number | string) =>
	`/users/circles/${circleId}/backups`;

/** Circle admins only; the API refuses anyone else. */
export const circleExportServices = {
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
		return authApi.get<CircleImportList>(`${backupsPath(circleId)}/imports/`);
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
