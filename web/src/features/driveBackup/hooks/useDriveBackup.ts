import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { driveBackupKeys } from "../api/queryKeys";
import { driveBackupServices } from "../api/services";
import type {
	BackupJobStatus,
	CircleExport,
	CircleImport,
	DriveBackup,
	DriveFolderInput,
} from "../types";

/** How often to look again while something runs in the background. */
export const POLL_MS = 5000;

const TOAST_PREFIX = "pages.circles.dashboard.drive_backup";
const EXPORT_TOAST_PREFIX = "pages.circles.dashboard.export_import";

/** Remembered across Google's redirect, so the callback page can go back to the circle. */
export const CONNECT_CIRCLE_STORAGE_KEY = "circles.driveConnectCircle";

export function driveCallbackUrl() {
	return `${window.location.origin}/drive/callback`;
}

function isBackupRunning(data: DriveBackup | undefined) {
	return Boolean(data?.connected && data.running);
}

/** The circle's Drive backup status; polls while a run is going. */
export function useDriveBackup(circleId: number | string) {
	return useQuery({
		queryKey: driveBackupKeys.drive(circleId),
		queryFn: () => driveBackupServices.getDrive(circleId),
		refetchInterval: (query) =>
			isBackupRunning(query.state.data) ? POLL_MS : false,
	});
}

/** Starts the Google consent and sends the browser there. */
export function useConnectDrive(circleId: number | string) {
	return useMutation({
		mutationFn: () =>
			driveBackupServices.startConnect(circleId, driveCallbackUrl()),
		meta: {
			toast: {
				useResponseMessages: true,
				error: { key: `${TOAST_PREFIX}.connect_failed` },
			},
		},
		onSuccess: ({ auth_url }) => {
			window.sessionStorage.setItem(
				CONNECT_CIRCLE_STORAGE_KEY,
				String(circleId),
			);
			window.location.assign(auth_url);
		},
	});
}

/** Finishes connecting with what Google sent back (the callback page). */
export function useFinishDriveConnect() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: ({ code, state }: { code: string; state: string }) =>
			driveBackupServices.finishConnect(code, state),
		onSuccess: ({ circle_id }) => {
			void queryClient.invalidateQueries({
				queryKey: driveBackupKeys.drive(circle_id),
			});
		},
	});
}

/** A mutation with the usual toasts that refreshes ``queryKey`` when it settles. */
function useRefreshingMutation<TInput, TResult>(
	queryKey: readonly unknown[],
	mutationFn: (input: TInput) => Promise<TResult>,
	toastKeys: { success?: string; error: string },
) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn,
		meta: {
			toast: {
				useResponseMessages: true,
				...(toastKeys.success ? { success: { key: toastKeys.success } } : {}),
				error: { key: toastKeys.error },
			},
		},
		onSettled: () => {
			void queryClient.invalidateQueries({ queryKey });
		},
	});
}

function useDriveMutation<TInput, TResult>(
	circleId: number | string,
	mutationFn: (input: TInput) => Promise<TResult>,
	keys: { success?: string; error: string },
) {
	return useRefreshingMutation(driveBackupKeys.drive(circleId), mutationFn, {
		success: keys.success ? `${TOAST_PREFIX}.${keys.success}` : undefined,
		error: `${TOAST_PREFIX}.${keys.error}`,
	});
}

export function useChooseDriveFolder(circleId: number | string) {
	return useDriveMutation(
		circleId,
		(input: DriveFolderInput) =>
			driveBackupServices.chooseFolder(circleId, input),
		{ success: "folder_saved", error: "folder_failed" },
	);
}

export function usePauseDriveBackup(circleId: number | string) {
	return useDriveMutation(
		circleId,
		(paused: boolean) => driveBackupServices.setPaused(circleId, paused),
		{ error: "save_failed" },
	);
}

export function useSyncDriveNow(circleId: number | string) {
	return useDriveMutation(
		circleId,
		() => driveBackupServices.syncNow(circleId),
		{ success: "sync_queued", error: "sync_failed" },
	);
}

/** A short-lived Google access token for the folder picker (only for the admin who connected). */
export function usePickerToken(circleId: number | string) {
	return useMutation({
		mutationFn: () => driveBackupServices.pickerToken(circleId),
	});
}

export function useDisconnectDrive(circleId: number | string) {
	return useDriveMutation(
		circleId,
		() => driveBackupServices.disconnect(circleId),
		{ success: "disconnected", error: "disconnect_failed" },
	);
}

/** Whether an export or import is still queued or running. */
export function isActiveJob(status: BackupJobStatus) {
	return status === "pending" || status === "running";
}

function hasActiveJob(items: { status: BackupJobStatus }[] | undefined) {
	return Boolean(items?.some((item) => isActiveJob(item.status)));
}

export function useCircleExports(circleId: number | string) {
	return useQuery({
		queryKey: driveBackupKeys.exports(circleId),
		queryFn: () => driveBackupServices.listExports(circleId),
		select: (data): CircleExport[] => data.results,
		refetchInterval: (query) =>
			hasActiveJob(query.state.data?.results) ? POLL_MS : false,
	});
}

export function useStartExport(circleId: number | string) {
	return useRefreshingMutation<void, CircleExport>(
		driveBackupKeys.exports(circleId),
		() => driveBackupServices.startExport(circleId),
		{
			success: `${EXPORT_TOAST_PREFIX}.export_started`,
			error: `${EXPORT_TOAST_PREFIX}.export_failed`,
		},
	);
}

/** Fetches a fresh download link (they last an hour) and opens it. */
export function useDownloadExport(circleId: number | string) {
	return useMutation({
		mutationFn: (exportId: string) =>
			driveBackupServices.exportDownloadUrl(circleId, exportId),
		meta: {
			toast: {
				useResponseMessages: true,
				error: { key: `${EXPORT_TOAST_PREFIX}.download_failed` },
			},
		},
		onSuccess: ({ url }) => {
			window.location.assign(url);
		},
	});
}

export function useCircleImports(circleId: number | string) {
	return useQuery({
		queryKey: driveBackupKeys.imports(circleId),
		queryFn: () => driveBackupServices.listImports(circleId),
		select: (data): CircleImport[] => data.results,
		refetchInterval: (query) =>
			hasActiveJob(query.state.data?.results) ? POLL_MS : false,
	});
}

export function useStartImport(circleId: number | string) {
	return useRefreshingMutation(
		driveBackupKeys.imports(circleId),
		(file: File) => driveBackupServices.startImport(circleId, file),
		{
			success: `${EXPORT_TOAST_PREFIX}.import_started`,
			error: `${EXPORT_TOAST_PREFIX}.import_failed`,
		},
	);
}
