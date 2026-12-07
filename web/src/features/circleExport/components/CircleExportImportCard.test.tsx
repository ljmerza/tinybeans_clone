import "@/i18n/config";
import { renderWithQueryClient } from "@/test-utils";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { circleExportServices } from "../api/services";
import type { CircleExport, CircleImport } from "../types";
import { CircleExportImportCard } from "./CircleExportImportCard";

const readyExport: CircleExport = {
	id: "exp-1",
	status: "ready",
	error: "",
	post_count: 42,
	file_size: 3 * 1024 * 1024,
	created_at: "2026-12-07T10:00:00Z",
	finished_at: "2026-12-07T10:05:00Z",
	expires_at: "2026-12-14T10:05:00Z",
};

afterEach(() => {
	vi.restoreAllMocks();
});

describe("CircleExportImportCard", () => {
	it("offers export only while import is switched off", async () => {
		vi.spyOn(circleExportServices, "listExports").mockResolvedValue({
			results: [],
		});
		vi.spyOn(circleExportServices, "listImports").mockResolvedValue({
			enabled: false,
			results: [],
		});

		renderWithQueryClient(<CircleExportImportCard circleId={7} />);

		expect(
			await screen.findByRole("button", { name: "Export circle" }),
		).toBeInTheDocument();
		expect(await screen.findByText("Export")).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "Import a zip" })).toBeNull();
	});

	it("starts an export and downloads a ready one", async () => {
		vi.spyOn(circleExportServices, "listExports").mockResolvedValue({
			results: [readyExport],
		});
		vi.spyOn(circleExportServices, "listImports").mockResolvedValue({
			enabled: true,
			results: [],
		});
		const start = vi
			.spyOn(circleExportServices, "startExport")
			.mockResolvedValue({ ...readyExport, id: "exp-2", status: "pending" });
		const link = vi
			.spyOn(circleExportServices, "exportDownloadUrl")
			.mockResolvedValue({ url: "https://minio.test/x.zip" });
		const assign = vi.fn();
		vi.spyOn(window, "location", "get").mockReturnValue({
			...window.location,
			assign,
		});

		renderWithQueryClient(<CircleExportImportCard circleId={7} />);
		expect(await screen.findByText(/42 posts, 3 MB/)).toBeInTheDocument();

		await act(async () =>
			fireEvent.click(screen.getByRole("button", { name: "Download" })),
		);
		expect(link).toHaveBeenCalledWith(7, "exp-1");
		await waitFor(() =>
			expect(assign).toHaveBeenCalledWith("https://minio.test/x.zip"),
		);

		await act(async () =>
			fireEvent.click(screen.getByRole("button", { name: "Export circle" })),
		);
		expect(start).toHaveBeenCalledWith(7);
	});

	it("uploads a chosen zip and reports the result", async () => {
		vi.spyOn(circleExportServices, "listExports").mockResolvedValue({
			results: [],
		});
		const done: CircleImport = {
			id: "imp-1",
			status: "ready",
			error: "",
			original_filename: "family.zip",
			counts: { posts: 10, skipped: 2, reassigned: 1 },
			created_at: "2026-12-07T10:00:00Z",
			finished_at: "2026-12-07T10:01:00Z",
		};
		vi.spyOn(circleExportServices, "listImports").mockResolvedValue({
			enabled: true,
			results: [done],
		});
		const upload = vi
			.spyOn(circleExportServices, "startImport")
			.mockResolvedValue({ ...done, status: "pending" });

		renderWithQueryClient(<CircleExportImportCard circleId={7} />);
		expect(
			await screen.findByText(
				"Imported 10 posts (2 already here, 1 by people not in this circle).",
			),
		).toBeInTheDocument();

		const file = new File(["zip"], "family.zip", { type: "application/zip" });
		await act(async () =>
			fireEvent.change(screen.getByTestId("import-file"), {
				target: { files: [file] },
			}),
		);
		expect(upload).toHaveBeenCalledWith(7, file);
	});

	it("says how many listed photos the zip didn't hold", async () => {
		vi.spyOn(circleExportServices, "listExports").mockResolvedValue({
			results: [],
		});
		vi.spyOn(circleExportServices, "listImports").mockResolvedValue({
			enabled: true,
			results: [
				{
					id: "imp-1",
					status: "ready",
					error: "",
					original_filename: "x.zip",
					counts: { posts: 3, skipped: 0, reassigned: 0, missing_media: 2 },
					created_at: "2026-12-07T10:00:00Z",
					finished_at: "2026-12-07T10:01:00Z",
				},
			],
		});

		renderWithQueryClient(<CircleExportImportCard circleId={7} />);

		expect(
			await screen.findByText(
				/2 photos or videos listed in the zip weren't in it and were skipped\./,
			),
		).toBeInTheDocument();
	});

	it("explains a failed import", async () => {
		vi.spyOn(circleExportServices, "listExports").mockResolvedValue({
			results: [],
		});
		vi.spyOn(circleExportServices, "listImports").mockResolvedValue({
			enabled: true,
			results: [
				{
					id: "imp-1",
					status: "failed",
					error: "not_a_backup",
					original_filename: "x.zip",
					counts: {},
					created_at: "2026-12-07T10:00:00Z",
					finished_at: null,
				},
			],
		});

		renderWithQueryClient(<CircleExportImportCard circleId={7} />);

		expect(
			await screen.findByText("That zip isn't a Circles export."),
		).toBeInTheDocument();
	});
});
