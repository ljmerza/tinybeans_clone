import { useMutation, useQuery } from "@tanstack/react-query";

import { useRefreshingMutation } from "@/lib/query/useRefreshingMutation";

import { circleExportKeys } from "../api/queryKeys";
import { circleExportServices } from "../api/services";
import { JOB_POLL_MS, hasActiveJob } from "../lib/jobs";
import type { CircleExport } from "../types";

const TOAST_PREFIX = "pages.circles.dashboard.export_import";

export function useCircleExports(circleId: number | string) {
	return useQuery({
		queryKey: circleExportKeys.exports(circleId),
		queryFn: () => circleExportServices.listExports(circleId),
		select: (data): CircleExport[] => data.results,
		refetchInterval: (query) =>
			hasActiveJob(query.state.data?.results) ? JOB_POLL_MS : false,
	});
}

export function useStartExport(circleId: number | string) {
	return useRefreshingMutation<void, CircleExport>(
		circleExportKeys.exports(circleId),
		() => circleExportServices.startExport(circleId),
		{
			success: `${TOAST_PREFIX}.export_started`,
			error: `${TOAST_PREFIX}.export_failed`,
		},
	);
}

/** Fetches a fresh download link (they last an hour) and opens it. */
export function useDownloadExport(circleId: number | string) {
	return useMutation({
		mutationFn: (exportId: string) =>
			circleExportServices.exportDownloadUrl(circleId, exportId),
		meta: {
			toast: {
				useResponseMessages: true,
				error: { key: `${TOAST_PREFIX}.download_failed` },
			},
		},
		onSuccess: ({ url }) => {
			window.location.assign(url);
		},
	});
}

/** Recent imports, and whether import is switched on at all. */
export function useCircleImports(circleId: number | string) {
	return useQuery({
		queryKey: circleExportKeys.imports(circleId),
		queryFn: () => circleExportServices.listImports(circleId),
		refetchInterval: (query) =>
			hasActiveJob(query.state.data?.results) ? JOB_POLL_MS : false,
	});
}

export function useStartImport(circleId: number | string) {
	return useRefreshingMutation(
		circleExportKeys.imports(circleId),
		(file: File) => circleExportServices.startImport(circleId, file),
		{
			success: `${TOAST_PREFIX}.import_started`,
			error: `${TOAST_PREFIX}.import_failed`,
		},
	);
}
