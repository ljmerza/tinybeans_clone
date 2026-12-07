import { Layout } from "@/components";
import { Button } from "@/components/ui/button";
import { CircleAiSetting } from "@/features/aiAssist";
import { CircleApiTokensCard } from "@/features/apiTokens";
import { useAuthSession } from "@/features/auth";
import { CircleExportImportCard } from "@/features/circleExport";
import {
	CircleBirthdayAlbumSetting,
	CircleInvitationManager,
	CircleMemberList,
	CircleMilestoneReviewSetting,
	CircleOnThisDaySetting,
	CircleRecapSetting,
	useCircleMembers,
} from "@/features/circles";
import { CircleDriveBackupCard } from "@/features/driveBackup";
import { MilestoneSuggestionsSection } from "@/features/milestoneSuggestions";
import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import "react-social-feed/styles.css";

interface CircleDashboardProps {
	circleId: number | string;
}

export function CircleDashboard({ circleId }: CircleDashboardProps) {
	const { t } = useTranslation();
	const { user } = useAuthSession();
	const { data, isLoading, error, refetch, isFetching } =
		useCircleMembers(circleId);

	const members = data?.members ?? [];
	const adminCount = useMemo(
		() => members.filter((member) => member.role === "admin").length,
		[members],
	);
	const currentUserMembership = useMemo(
		() => members.find((member) => member.user.id === user?.id),
		[members, user?.id],
	);
	const isAdmin = currentUserMembership?.role === "admin";
	const circle = data?.circle;

	if (isLoading && !data) {
		return (
			<Layout.Loading
				message={t("pages.circles.dashboard.loading")}
				spinnerSize="sm"
			/>
		);
	}

	if (error) {
		return (
			<Layout.Error
				title={t("pages.circles.dashboard.error_title")}
				message={t("pages.circles.dashboard.error_message")}
				actionLabel={t("pages.circles.dashboard.retry")}
				onAction={() => refetch()}
			/>
		);
	}

	return (
		<Layout>
			<div className="container-page space-y-8">
				<div className="space-y-4">
					<Button asChild variant="ghost" size="sm" className="px-0">
						<Link to="/profile/circles">
							{t("pages.circles.dashboard.back_to_list")}
						</Link>
					</Button>

					<div className="space-y-2">
						<h1 className="heading-2">
							{circle?.name ?? t("pages.circles.dashboard.title_fallback")}
						</h1>
						<p className="text-subtitle">
							{t("pages.circles.dashboard.description", {
								count: circle?.member_count ?? members.length,
							})}
						</p>
						<div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
							<span>
								{t("pages.circles.dashboard.admin_count", {
									count: adminCount,
								})}
							</span>
							<span>&middot;</span>
							<span>
								{t("pages.circles.dashboard.member_count", {
									count: members.length,
								})}
							</span>
							{isFetching ? (
								<>
									<span>&middot;</span>
									<Layout.Loading showHeader={false}
										layout="inline"
										spinnerSize="sm"
										className="text-sm text-muted-foreground"
										message={t("pages.circles.dashboard.refreshing")}
									/>
								</>
							) : null}
						</div>
					</div>
				</div>

				{isAdmin && (
					<div className="grid gap-6 md:grid-cols-2">
						<CircleRecapSetting
							circleId={circleId}
							enabled={circle?.monthly_recap_enabled ?? false}
						/>
						<CircleOnThisDaySetting
							circleId={circleId}
							frequency={circle?.on_this_day_frequency}
						/>
						<CircleBirthdayAlbumSetting
							circleId={circleId}
							enabled={circle?.birthday_album_enabled ?? false}
						/>
						<CircleMilestoneReviewSetting
							circleId={circleId}
							enabled={circle?.review_ai_milestones ?? false}
						/>
						<CircleAiSetting circleId={circleId} />
						<CircleApiTokensCard circleId={circleId} />
						<CircleDriveBackupCard circleId={circleId} />
						<CircleExportImportCard circleId={circleId} />
					</div>
				)}

				{/* Also here so picks can be reviewed before the Milestones album exists. */}
				{isAdmin && <MilestoneSuggestionsSection circleId={circleId} />}

				<CircleInvitationManager circleId={circleId} />

				<CircleMemberList circleId={circleId} isAdmin={isAdmin} />
			</div>
		</Layout>
	);
}
