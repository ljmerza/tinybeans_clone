import { StatusMessage } from "@/components";
import { Button } from "@/components/ui/button";
import { useRef } from "react";
import { useTranslation } from "react-i18next";

import {
	useCircleExports,
	useCircleImports,
	useDownloadExport,
	useStartExport,
	useStartImport,
} from "../hooks";
import { isActiveJob } from "../lib/jobs";
import type { CircleExport, CircleImport } from "../types";

const PREFIX = "pages.circles.dashboard.export_import";

export interface CircleExportImportCardProps {
	circleId: number | string;
}

function formatSize(bytes: number, locale: string) {
	const units = ["B", "KB", "MB", "GB"];
	let value = bytes;
	let unit = 0;
	while (value >= 1024 && unit < units.length - 1) {
		value /= 1024;
		unit += 1;
	}
	return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(value)} ${units[unit]}`;
}

/**
 * Download the whole circle as a zip (posts, original photos and videos,
 * comments), and, once import is switched on, read such a zip into this
 * circle. Only render it for circle admins.
 */
export function CircleExportImportCard({
	circleId,
}: CircleExportImportCardProps) {
	const { t } = useTranslation();
	const exports = useCircleExports(circleId);
	const imports = useCircleImports(circleId);
	const startExport = useStartExport(circleId);
	const startImport = useStartImport(circleId);
	const fileInput = useRef<HTMLInputElement>(null);

	const latestExport = exports.data?.[0];
	const importEnabled = imports.data?.enabled ?? false;
	const latestImport = imports.data?.results[0];
	const exportBusy = latestExport ? isActiveJob(latestExport.status) : false;
	const importBusy = latestImport ? isActiveJob(latestImport.status) : false;

	return (
		<div className="bg-card text-card-foreground border border-border rounded-lg shadow-md p-6 space-y-4">
			<div className="space-y-1">
				<h2 className="font-medium leading-none">
					{t(importEnabled ? `${PREFIX}.title` : `${PREFIX}.export_title`)}
				</h2>
				<p className="text-sm text-muted-foreground">
					{t(
						importEnabled
							? `${PREFIX}.description`
							: `${PREFIX}.export_description`,
					)}
				</p>
			</div>

			<div className="space-y-2">
				<Button
					type="button"
					size="sm"
					variant="outline"
					isLoading={startExport.isPending}
					disabled={exportBusy}
					onClick={() => startExport.mutate()}
				>
					{t(`${PREFIX}.export`)}
				</Button>
				{latestExport && (
					<ExportStatus circleId={circleId} item={latestExport} />
				)}
			</div>

			{importEnabled && (
				<div className="space-y-2">
					<input
						ref={fileInput}
						type="file"
						accept=".zip,application/zip"
						className="hidden"
						data-testid="import-file"
						onChange={(event) => {
							const file = event.target.files?.[0];
							if (file) startImport.mutate(file);
							event.target.value = "";
						}}
					/>
					<Button
						type="button"
						size="sm"
						variant="outline"
						isLoading={startImport.isPending}
						disabled={importBusy}
						onClick={() => fileInput.current?.click()}
					>
						{t(`${PREFIX}.import`)}
					</Button>
					<p className="text-xs text-muted-foreground">
						{t(`${PREFIX}.import_help`)}
					</p>
					{latestImport && <ImportStatus item={latestImport} />}
				</div>
			)}
		</div>
	);
}

function ExportStatus({
	circleId,
	item,
}: {
	circleId: number | string;
	item: CircleExport;
}) {
	const { t, i18n } = useTranslation();
	const download = useDownloadExport(circleId);

	if (isActiveJob(item.status)) {
		return (
			<p className="text-sm text-muted-foreground">
				{t(`${PREFIX}.export_running`)}
			</p>
		);
	}
	if (item.status === "failed") {
		return (
			<StatusMessage variant="error">
				{t(`${PREFIX}.export_error`)}
			</StatusMessage>
		);
	}
	if (item.status !== "ready") return null;
	return (
		<div className="flex flex-wrap items-center gap-2 text-sm">
			<span className="text-muted-foreground">
				{t(`${PREFIX}.export_ready`, {
					count: item.post_count,
					size: formatSize(item.file_size ?? 0, i18n.language),
					until: item.expires_at
						? new Intl.DateTimeFormat(i18n.language, {
								dateStyle: "medium",
							}).format(new Date(item.expires_at))
						: "",
				})}
			</span>
			<Button
				type="button"
				size="sm"
				variant="link"
				className="px-0"
				isLoading={download.isPending}
				onClick={() => download.mutate(item.id)}
			>
				{t(`${PREFIX}.download`)}
			</Button>
		</div>
	);
}

function ImportStatus({ item }: { item: CircleImport }) {
	const { t } = useTranslation();
	if (isActiveJob(item.status)) {
		return (
			<p className="text-sm text-muted-foreground">
				{t(`${PREFIX}.import_running`, { count: item.counts.posts ?? 0 })}
			</p>
		);
	}
	if (item.status === "failed") {
		return (
			<StatusMessage variant="error">
				{t(`${PREFIX}.import_errors.${item.error}`, {
					defaultValue: t(`${PREFIX}.import_errors.unknown`),
				})}
			</StatusMessage>
		);
	}
	const missing = item.counts.missing_media ?? 0;
	return (
		<StatusMessage variant={missing ? "warning" : "success"}>
			{t(`${PREFIX}.import_done`, {
				count: item.counts.posts ?? 0,
				skipped: item.counts.skipped ?? 0,
				reassigned: item.counts.reassigned ?? 0,
			})}
			{missing > 0 &&
				` ${t(`${PREFIX}.import_missing_media`, { count: missing })}`}
		</StatusMessage>
	);
}
