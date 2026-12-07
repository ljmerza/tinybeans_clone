import "@/i18n/config";
import { renderWithQueryClient } from "@/test-utils";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { driveBackupServices } from "../api/services";
import * as picker from "../lib/googlePicker";
import type { ConnectedDriveBackup } from "../types";
import { CircleDriveBackupCard } from "./CircleDriveBackupCard";

const connected = (
	overrides: Partial<ConnectedDriveBackup> = {},
): ConnectedDriveBackup => ({
	available: true,
	connected: true,
	google_email: "ada@gmail.com",
	connected_by: { id: 1, name: "Ada Admin" },
	is_connector: true,
	folder: { id: "folder-1", name: "Circles backup" },
	status: "active",
	needs_folder: false,
	needs_reconnect: false,
	last_error: "",
	last_run_at: "2026-12-07T10:00:00Z",
	last_success_at: "2026-12-07T10:00:00Z",
	backed_up_posts: 12,
	total_posts: 12,
	running: null,
	picker: null,
	...overrides,
});

afterEach(() => {
	vi.restoreAllMocks();
	window.sessionStorage.clear();
});

describe("CircleDriveBackupCard", () => {
	it("renders nothing when the server has no Google OAuth client", async () => {
		const get = vi
			.spyOn(driveBackupServices, "getDrive")
			.mockResolvedValue({ available: false, connected: false, picker: null });

		const { container } = renderWithQueryClient(
			<CircleDriveBackupCard circleId={7} />,
		);

		await waitFor(() => expect(get).toHaveBeenCalledWith(7));
		expect(container).toBeEmptyDOMElement();
	});

	it("connect sends the admin to Google's consent screen", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue({
			available: true,
			connected: false,
			picker: null,
		});
		const start = vi
			.spyOn(driveBackupServices, "startConnect")
			.mockResolvedValue({
				auth_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1",
			});
		const assign = vi.fn();
		vi.spyOn(window, "location", "get").mockReturnValue({
			...window.location,
			origin: "http://localhost:3000",
			assign,
		});

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		await act(async () =>
			fireEvent.click(
				await screen.findByRole("button", { name: "Connect Google Drive" }),
			),
		);

		expect(start).toHaveBeenCalledWith(
			7,
			"http://localhost:3000/drive/callback",
		);
		await waitFor(() =>
			expect(assign).toHaveBeenCalledWith(
				"https://accounts.google.com/o/oauth2/v2/auth?x=1",
			),
		);
		expect(window.sessionStorage.getItem("circles.driveConnectCircle")).toBe(
			"7",
		);
	});

	it("asks for a folder and creates one by name", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(
			connected({ status: "needs_folder", needs_folder: true, folder: null }),
		);
		const choose = vi
			.spyOn(driveBackupServices, "chooseFolder")
			.mockResolvedValue(connected());

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		expect(
			await screen.findByText("Choose the Drive folder to back up to."),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Choose a folder in Drive" }),
		).toBeNull();
		fireEvent.change(screen.getByLabelText("New folder name"), {
			target: { value: "Family photos" },
		});
		await act(async () =>
			fireEvent.click(screen.getByRole("button", { name: "Create folder" })),
		);

		expect(choose).toHaveBeenCalledWith(7, { create_name: "Family photos" });
	});

	it("renames the folder in place", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(connected());
		const rename = vi
			.spyOn(driveBackupServices, "renameFolder")
			.mockResolvedValue(
				connected({ folder: { id: "folder-1", name: "Our family" } }),
			);
		const choose = vi.spyOn(driveBackupServices, "chooseFolder");

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		fireEvent.click(
			await screen.findByRole("button", { name: "Rename folder" }),
		);
		const field = screen.getByLabelText("Folder name");
		expect(field).toHaveValue("Circles backup");
		fireEvent.change(field, { target: { value: " Our family " } });
		await act(async () =>
			fireEvent.click(screen.getByRole("button", { name: "Save" })),
		);

		expect(rename).toHaveBeenCalledWith(7, "Our family");
		expect(choose).not.toHaveBeenCalled();
		await waitFor(() =>
			expect(screen.queryByLabelText("Folder name")).toBeNull(),
		);
	});

	it("uses the Google Picker when the server offers it", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(
			connected({
				status: "needs_folder",
				needs_folder: true,
				folder: null,
				picker: { api_key: "k", app_id: "123" },
			}),
		);
		vi.spyOn(driveBackupServices, "pickerToken").mockResolvedValue({
			access_token: "token",
		});
		const pick = vi
			.spyOn(picker, "pickDriveFolder")
			.mockResolvedValue({ id: "picked", name: "Photos" });
		const choose = vi
			.spyOn(driveBackupServices, "chooseFolder")
			.mockResolvedValue(connected());

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		await act(async () =>
			fireEvent.click(
				await screen.findByRole("button", { name: "Choose a folder in Drive" }),
			),
		);

		await waitFor(() =>
			expect(choose).toHaveBeenCalledWith(7, { folder_id: "picked" }),
		);
		expect(pick.mock.calls[0][1]).toBe("token");
	});

	it("shows progress, backs up now and pauses", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(
			connected({ backed_up_posts: 3, total_posts: 5 }),
		);
		const sync = vi
			.spyOn(driveBackupServices, "syncNow")
			.mockResolvedValue({ queued: true });
		const pause = vi
			.spyOn(driveBackupServices, "setPaused")
			.mockResolvedValue(connected({ status: "paused" }));

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		expect(
			await screen.findByText("3 of 5 posts backed up"),
		).toBeInTheDocument();
		expect(screen.getByText("Backing up to ada@gmail.com")).toBeInTheDocument();

		await act(async () =>
			fireEvent.click(screen.getByRole("button", { name: "Back up now" })),
		);
		expect(sync).toHaveBeenCalledWith(7);
		await act(async () =>
			fireEvent.click(screen.getByRole("switch", { name: "Pause backups" })),
		);
		expect(pause).toHaveBeenCalledWith(7, true);
	});

	it("offers to reconnect when Google access was revoked", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(
			connected({
				status: "reauth_required",
				needs_reconnect: true,
				last_error: "reauth_required",
			}),
		);

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);

		expect(
			await screen.findByRole("button", { name: "Reconnect Google Drive" }),
		).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "Back up now" })).toBeNull();
	});

	it("disconnects after confirming", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(connected());
		const disconnect = vi
			.spyOn(driveBackupServices, "disconnect")
			.mockResolvedValue(undefined);

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);
		fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
		expect(
			await screen.findByText(
				"Backups stop and Circles loses access to the Google account. Everything already in Drive stays there.",
			),
		).toBeInTheDocument();
		const dialogButtons = screen.getAllByRole("button", { name: "Disconnect" });
		await act(async () =>
			fireEvent.click(dialogButtons[dialogButtons.length - 1]),
		);

		expect(disconnect).toHaveBeenCalledWith(7);
	});

	it("names the admin whose Google account holds the backup", async () => {
		vi.spyOn(driveBackupServices, "getDrive").mockResolvedValue(
			connected({ is_connector: false }),
		);

		renderWithQueryClient(<CircleDriveBackupCard circleId={7} />);

		expect(
			await screen.findByText("Connected by Ada Admin"),
		).toBeInTheDocument();
	});
});
