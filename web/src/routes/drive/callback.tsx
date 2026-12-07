import { Layout } from "@/components/Layout";
import { requireAuth } from "@/features/auth";
import {
	CONNECT_CIRCLE_STORAGE_KEY,
	useFinishDriveConnect,
} from "@/features/driveBackup";
import type { HttpError } from "@/lib/httpClient";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { z } from "zod";

const searchParamsSchema = z.object({
	code: z.string().optional(),
	state: z.string().optional(),
	error: z.string().optional(),
});

export const Route = createFileRoute("/drive/callback")({
	validateSearch: searchParamsSchema,
	// Only admins start this; after Google's full-page redirect the session is restored like any page.
	beforeLoad: requireAuth,
	component: DriveCallbackPage,
});

const PREFIX = "pages.drive_callback";

/** Google sends the admin here after the Drive consent; the API finishes connecting. */
export function DriveCallbackPage() {
	const { t } = useTranslation();
	const navigate = useNavigate();
	const search = Route.useSearch();
	const finish = useFinishDriveConnect();
	const started = useRef(false);
	const circleId = window.sessionStorage.getItem(CONNECT_CIRCLE_STORAGE_KEY);

	const backToCircle = () => {
		window.sessionStorage.removeItem(CONNECT_CIRCLE_STORAGE_KEY);
		if (circleId) {
			void navigate({ to: "/circles/$circleId", params: { circleId } });
		} else {
			void navigate({ to: "/profile/circles" });
		}
	};

	useEffect(() => {
		if (started.current || search.error || !search.code || !search.state)
			return;
		started.current = true;
		finish.mutate(
			{ code: search.code, state: search.state },
			{
				onSuccess: ({ circle_id }) => {
					window.sessionStorage.removeItem(CONNECT_CIRCLE_STORAGE_KEY);
					void navigate({
						to: "/circles/$circleId",
						params: { circleId: String(circle_id) },
					});
				},
			},
		);
	}, [finish, navigate, search.code, search.error, search.state]);

	const failed =
		search.error || !search.code || !search.state || finish.isError;
	if (failed) {
		const code = (
			(finish.error as HttpError | null)?.data as { error?: string } | undefined
		)?.error;
		const message =
			search.error === "access_denied"
				? t(`${PREFIX}.cancelled`)
				: code
					? t(code, { defaultValue: t(`${PREFIX}.failed`) })
					: t(`${PREFIX}.failed`);
		return (
			<Layout.Error
				title={t(`${PREFIX}.error_title`)}
				message={message}
				actionLabel={t(`${PREFIX}.back`)}
				onAction={backToCircle}
			/>
		);
	}

	return (
		<Layout.Loading message={t(`${PREFIX}.connecting`)} spinnerSize="sm" />
	);
}
