/**
 * Opens Google's folder picker. Picking a folder there is also what lets the
 * app (which only has `drive.file` access) write into it.
 */

import type { DrivePickerConfig } from "../types";

const SCRIPT_URL = "https://apis.google.com/js/api.js";
const FOLDER_MIME = "application/vnd.google-apps.folder";

/** The few Picker API calls this file makes. */
interface PickerBuilder {
	addView(view: unknown): PickerBuilder;
	setOAuthToken(token: string): PickerBuilder;
	setDeveloperKey(key: string): PickerBuilder;
	setAppId(appId: string): PickerBuilder;
	setTitle(title: string): PickerBuilder;
	setCallback(callback: (data: PickerResult) => void): PickerBuilder;
	build(): { setVisible(visible: boolean): void };
}

interface PickerResult {
	action: string;
	docs?: { id: string; name: string }[];
}

interface PickerNamespace {
	PickerBuilder: new () => PickerBuilder;
	DocsView: new (
		viewId: unknown,
	) => {
		setSelectFolderEnabled(enabled: boolean): unknown;
		setIncludeFolders(include: boolean): unknown;
		setMimeTypes(types: string): unknown;
	};
	ViewId: { FOLDERS: unknown };
	Action: { PICKED: string; CANCEL: string };
}

declare global {
	interface Window {
		gapi?: { load(name: string, callback: () => void): void };
		google?: { picker?: PickerNamespace };
	}
}

let loading: Promise<PickerNamespace> | null = null;

function loadPicker(): Promise<PickerNamespace> {
	if (window.google?.picker) return Promise.resolve(window.google.picker);
	if (loading) return loading;
	loading = new Promise<PickerNamespace>((resolve, reject) => {
		const script = document.createElement("script");
		script.src = SCRIPT_URL;
		script.async = true;
		script.onerror = () => {
			loading = null;
			reject(new Error("Could not load the Google Picker"));
		};
		script.onload = () => {
			window.gapi?.load("picker", () => {
				if (window.google?.picker) resolve(window.google.picker);
				else reject(new Error("Google Picker missing after load"));
			});
		};
		document.head.appendChild(script);
	});
	return loading;
}

/** Resolves with the picked folder, or `null` when the admin closes the picker. */
export async function pickDriveFolder(
	config: DrivePickerConfig,
	accessToken: string,
	title: string,
): Promise<{ id: string; name: string } | null> {
	const picker = await loadPicker();
	return new Promise((resolve) => {
		const view = new picker.DocsView(picker.ViewId.FOLDERS);
		view.setSelectFolderEnabled(true);
		view.setIncludeFolders(true);
		view.setMimeTypes(FOLDER_MIME);
		new picker.PickerBuilder()
			.addView(view)
			.setOAuthToken(accessToken)
			.setDeveloperKey(config.api_key)
			.setAppId(config.app_id)
			.setTitle(title)
			.setCallback((data) => {
				if (data.action === picker.Action.PICKED && data.docs?.[0]) {
					resolve({ id: data.docs[0].id, name: data.docs[0].name });
				} else if (data.action === picker.Action.CANCEL) {
					resolve(null);
				}
			})
			.build()
			.setVisible(true);
	});
}
