import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useRefreshingMutation } from "@/lib/query/useRefreshingMutation";

import { driveBackupKeys } from "../api/queryKeys";
import { driveBackupServices } from "../api/services";
import { CONNECT_CIRCLE_STORAGE_KEY, driveCallbackUrl } from "../lib/connect";
import type { DriveBackup, DriveFolderInput } from "../types";

/** How often to look again while something runs in the background. */
export const POLL_MS = 5000;

const TOAST_PREFIX = "pages.circles.dashboard.drive_backup";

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

export function useRenameDriveFolder(circleId: number | string) {
	return useDriveMutation(
		circleId,
		(name: string) => driveBackupServices.renameFolder(circleId, name),
		{ success: "folder_renamed", error: "rename_failed" },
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
