import { ConfirmDialog, StatusMessage } from "@/components";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import {
	useChooseDriveFolder,
	useConnectDrive,
	useDisconnectDrive,
	useDriveBackup,
	usePauseDriveBackup,
	usePickerToken,
	useRenameDriveFolder,
	useSyncDriveNow,
} from "../hooks";
import { pickDriveFolder } from "../lib/googlePicker";
import type { ConnectedDriveBackup } from "../types";

const PREFIX = "pages.circles.dashboard.drive_backup";

export interface CircleDriveBackupCardProps {
	circleId: number | string;
}

/**
 * Google Drive backup on a circle's settings page: connect a Google account
 * (the backup goes in a "Circles backup" folder right away), rename or change
 * the folder, and watch the backup. Renders nothing when the server has
 * no Google OAuth client. Only render it for circle admins.
 */
export function CircleDriveBackupCard({
	circleId,
}: CircleDriveBackupCardProps) {
	const { t } = useTranslation();
	const drive = useDriveBackup(circleId);
	const connect = useConnectDrive(circleId);
	const data = drive.data;
	if (!data?.available) return null;

	return (
		<div className="bg-card text-card-foreground border border-border rounded-lg shadow-md p-6 space-y-4">
			<div className="space-y-1">
				<h2 className="font-medium leading-none">{t(`${PREFIX}.title`)}</h2>
				<p className="text-sm text-muted-foreground">
					{t(`${PREFIX}.description`)}
				</p>
			</div>
			{data.connected ? (
				<ConnectedBackup circleId={circleId} backup={data} />
			) : (
				<Button
					type="button"
					size="sm"
					isLoading={connect.isPending}
					onClick={() => connect.mutate()}
				>
					{t(`${PREFIX}.connect`)}
				</Button>
			)}
		</div>
	);
}

function ConnectedBackup({
	circleId,
	backup,
}: {
	circleId: number | string;
	backup: ConnectedDriveBackup;
}) {
	const { t, i18n } = useTranslation();
	const fieldId = useId();
	const connect = useConnectDrive(circleId);
	const pause = usePauseDriveBackup(circleId);
	const sync = useSyncDriveNow(circleId);
	const disconnect = useDisconnectDrive(circleId);
	const [confirmingDisconnect, setConfirmingDisconnect] = useState(false);
	const [changingFolder, setChangingFolder] = useState(false);
	const [renamingFolder, setRenamingFolder] = useState(false);

	const formatDateTime = (value: string) =>
		new Intl.DateTimeFormat(i18n.language, {
			dateStyle: "medium",
			timeStyle: "short",
		}).format(new Date(value));
	const { needs_folder: needsFolder, needs_reconnect: needsReconnect } = backup;
	const paused = pause.isPending
		? (pause.variables ?? backup.status === "paused")
		: backup.status === "paused";

	return (
		<div className="space-y-4">
			<div className="space-y-1 text-sm">
				<p>
					{t(`${PREFIX}.account`, {
						email: backup.google_email || t(`${PREFIX}.unknown_account`),
					})}
				</p>
				{backup.connected_by && !backup.is_connector && (
					<p className="text-muted-foreground">
						{t(`${PREFIX}.connected_by`, { name: backup.connected_by.name })}
					</p>
				)}
				{backup.folder && (
					<p className="text-muted-foreground">
						{t(`${PREFIX}.folder`, { name: backup.folder.name })}
					</p>
				)}
			</div>

			{backup.status !== "active" && (
				<StatusMessage
					variant={backup.status === "paused" ? "info" : "warning"}
				>
					{t(`${PREFIX}.statuses.${backup.status}`)}
				</StatusMessage>
			)}

			{renamingFolder && backup.folder && (
				<FolderRenamer
					circleId={circleId}
					currentName={backup.folder.name}
					onDone={() => setRenamingFolder(false)}
				/>
			)}

			{(needsFolder || changingFolder) && (
				<FolderChooser
					circleId={circleId}
					backup={backup}
					onDone={() => setChangingFolder(false)}
				/>
			)}

			{!needsFolder && (
				<div className="space-y-1 text-sm text-muted-foreground">
					{backup.running ? (
						<p>
							{t(`${PREFIX}.running`, {
								count: backup.running.counts.posts ?? 0,
							})}
						</p>
					) : (
						<p>
							{backup.last_success_at
								? t(`${PREFIX}.last_success`, {
										when: formatDateTime(backup.last_success_at),
									})
								: t(`${PREFIX}.never_succeeded`)}
						</p>
					)}
					<p>
						{t(`${PREFIX}.progress`, {
							count: backup.total_posts,
							done: backup.backed_up_posts,
						})}
					</p>
					{backup.last_error && !needsReconnect && (
						<p className="text-amber-700 dark:text-amber-400">
							{t(`${PREFIX}.errors.${backup.last_error}`, {
								defaultValue: t(`${PREFIX}.errors.unknown`),
							})}
						</p>
					)}
				</div>
			)}

			{(backup.status === "active" || backup.status === "paused") && (
				<div className="flex items-center justify-between gap-4">
					<Label htmlFor={`${fieldId}-paused`}>{t(`${PREFIX}.pause`)}</Label>
					<Switch
						id={`${fieldId}-paused`}
						checked={paused}
						disabled={pause.isPending}
						onCheckedChange={(next) => pause.mutate(next)}
					/>
				</div>
			)}

			<div className="flex flex-wrap gap-2">
				{backup.status === "active" && (
					<Button
						type="button"
						size="sm"
						variant="outline"
						isLoading={sync.isPending}
						disabled={Boolean(backup.running)}
						onClick={() => sync.mutate(undefined)}
					>
						{t(`${PREFIX}.sync_now`)}
					</Button>
				)}
				{backup.status === "drive_full" && (
					<Button
						type="button"
						size="sm"
						variant="outline"
						isLoading={pause.isPending}
						onClick={() => pause.mutate(false)}
					>
						{t(`${PREFIX}.try_again`)}
					</Button>
				)}
				{backup.folder &&
					!needsFolder &&
					!changingFolder &&
					!renamingFolder &&
					!needsReconnect && (
						<Button
							type="button"
							size="sm"
							variant="outline"
							onClick={() => setRenamingFolder(true)}
						>
							{t(`${PREFIX}.rename_folder`)}
						</Button>
					)}
				{!needsFolder && !changingFolder && !needsReconnect && (
					<Button
						type="button"
						size="sm"
						variant="outline"
						onClick={() => {
							setRenamingFolder(false);
							setChangingFolder(true);
						}}
					>
						{t(`${PREFIX}.change_folder`)}
					</Button>
				)}
				{needsReconnect && (
					<Button
						type="button"
						size="sm"
						isLoading={connect.isPending}
						onClick={() => connect.mutate()}
					>
						{t(`${PREFIX}.reconnect`)}
					</Button>
				)}
				<Button
					type="button"
					size="sm"
					variant="ghost"
					onClick={() => setConfirmingDisconnect(true)}
				>
					{t(`${PREFIX}.disconnect`)}
				</Button>
			</div>

			<ConfirmDialog
				open={confirmingDisconnect}
				onOpenChange={setConfirmingDisconnect}
				title={t(`${PREFIX}.disconnect_title`)}
				description={t(`${PREFIX}.disconnect_description`)}
				confirmLabel={t(`${PREFIX}.disconnect`)}
				cancelLabel={t("common.cancel")}
				isLoading={disconnect.isPending}
				onConfirm={async () => {
					try {
						await disconnect.mutateAsync(undefined);
						setConfirmingDisconnect(false);
					} catch {
						// The mutation's error toast explains it.
					}
				}}
			/>
		</div>
	);
}

function FolderRenamer({
	circleId,
	currentName,
	onDone,
}: {
	circleId: number | string;
	currentName: string;
	onDone: () => void;
}) {
	const { t } = useTranslation();
	const fieldId = useId();
	const rename = useRenameDriveFolder(circleId);
	const [name, setName] = useState(currentName);

	return (
		<form
			className="flex flex-wrap items-end gap-2 rounded-md border border-border p-4"
			onSubmit={async (event) => {
				event.preventDefault();
				if (!name.trim()) return;
				try {
					await rename.mutateAsync(name.trim());
					onDone();
				} catch {
					// The mutation's error toast explains it.
				}
			}}
		>
			<div className="space-y-1">
				<Label htmlFor={`${fieldId}-rename`}>
					{t(`${PREFIX}.rename_folder_label`)}
				</Label>
				<Input
					id={`${fieldId}-rename`}
					value={name}
					maxLength={100}
					onChange={(event) => setName(event.target.value)}
				/>
			</div>
			<Button
				type="submit"
				size="sm"
				isLoading={rename.isPending}
				disabled={!name.trim() || name.trim() === currentName}
			>
				{t("common.save")}
			</Button>
			<Button type="button" size="sm" variant="ghost" onClick={onDone}>
				{t("common.cancel")}
			</Button>
		</form>
	);
}

function FolderChooser({
	circleId,
	backup,
	onDone,
}: {
	circleId: number | string;
	backup: ConnectedDriveBackup;
	onDone: () => void;
}) {
	const { t } = useTranslation();
	const fieldId = useId();
	const choose = useChooseDriveFolder(circleId);
	const pickerToken = usePickerToken(circleId);
	const [name, setName] = useState(() => t(`${PREFIX}.default_folder_name`));
	const [pickerError, setPickerError] = useState(false);
	const [picking, setPicking] = useState(false);
	const canPick = Boolean(backup.picker && backup.is_connector);

	const pick = async () => {
		if (!backup.picker) return;
		setPickerError(false);
		setPicking(true);
		try {
			const { access_token } = await pickerToken.mutateAsync();
			const folder = await pickDriveFolder(
				backup.picker,
				access_token,
				t(`${PREFIX}.picker_title`),
			);
			if (folder) {
				await choose.mutateAsync({ folder_id: folder.id });
				onDone();
			}
		} catch {
			setPickerError(true);
		} finally {
			setPicking(false);
		}
	};

	return (
		<div className="space-y-3 rounded-md border border-border p-4">
			<p className="text-sm">{t(`${PREFIX}.choose_folder_help`)}</p>
			{canPick && (
				<Button
					type="button"
					size="sm"
					isLoading={picking}
					onClick={() => void pick()}
				>
					{t(`${PREFIX}.pick_folder`)}
				</Button>
			)}
			{pickerError && (
				<StatusMessage variant="error">
					{t(`${PREFIX}.picker_failed`)}
				</StatusMessage>
			)}
			<form
				className="flex flex-wrap items-end gap-2"
				onSubmit={async (event) => {
					event.preventDefault();
					if (!name.trim()) return;
					try {
						await choose.mutateAsync({ create_name: name.trim() });
						onDone();
					} catch {
						// The mutation's error toast explains it.
					}
				}}
			>
				<div className="space-y-1">
					<Label htmlFor={`${fieldId}-name`}>
						{t(`${PREFIX}.new_folder_label`)}
					</Label>
					<Input
						id={`${fieldId}-name`}
						value={name}
						maxLength={100}
						onChange={(event) => setName(event.target.value)}
					/>
				</div>
				<Button
					type="submit"
					size="sm"
					variant={canPick ? "outline" : "default"}
					isLoading={choose.isPending && !picking}
					disabled={!name.trim()}
				>
					{t(`${PREFIX}.create_folder`)}
				</Button>
			</form>
		</div>
	);
}
