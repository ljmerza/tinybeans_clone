/** Remembered across Google's redirect, so the callback page can go back to the circle. */
export const CONNECT_CIRCLE_STORAGE_KEY = "circles.driveConnectCircle";

/** Where Google sends the admin back after the consent (must be an authorized redirect URI). */
export function driveCallbackUrl() {
	return `${window.location.origin}/drive/callback`;
}
