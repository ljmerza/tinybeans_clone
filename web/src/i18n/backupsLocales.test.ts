import { describe, expect, it } from "vitest";

import en from "./locales/en.json";
import es from "./locales/es.json";
import it_ from "./locales/it.json";

/** The namespaces added for the Google Drive backup, export and import. */
const NAMESPACES = [
	"backups",
	"pages.drive_callback",
	"pages.circles.dashboard.drive_backup",
	"pages.circles.dashboard.export_import",
];

type Tree = { [key: string]: Tree | string };

function at(tree: Tree, path: string): Tree | string | undefined {
	return path
		.split(".")
		.reduce<Tree | string | undefined>(
			(node, part) => (typeof node === "object" ? node[part] : undefined),
			tree,
		);
}

function leafPaths(node: Tree | string, prefix: string): string[] {
	if (typeof node === "string") return [prefix];
	return Object.entries(node).flatMap(([key, child]) =>
		leafPaths(child, `${prefix}.${key}`),
	);
}

describe("Backup locale keys", () => {
	const locales = { es, it: it_ } as Record<string, unknown>;

	it.each(NAMESPACES)("%s exists in English", (namespace) => {
		expect(typeof at(en as unknown as Tree, namespace)).toBe("object");
	});

	it.each(Object.keys(locales))(
		"%s has every English key, translated",
		(locale) => {
			const tree = locales[locale] as Tree;
			for (const path of NAMESPACES.flatMap((namespace) =>
				leafPaths(at(en as unknown as Tree, namespace) as Tree, namespace),
			)) {
				const value = at(tree, path);
				expect(typeof value, `${locale}: ${path}`).toBe("string");
				expect((value as string).trim(), `${locale}: ${path}`).not.toBe("");
			}
		},
	);

	it("has a message for every error code the backups API returns", () => {
		const codes = [
			"invalid_redirect_uri",
			"invalid_state",
			"exchange_failed",
			"drive_scope_missing",
			"no_refresh_token",
			"google_unreachable",
			"refresh_failed",
			"folder_required",
			"reconnect_required",
			"folder_not_usable",
			"reauth_required",
			"not_active",
			"run_in_progress",
			"export_in_progress",
			"file_required",
			"file_too_large",
			"not_a_zip",
			"import_in_progress",
		];
		for (const code of codes) {
			expect(typeof at(en as unknown as Tree, `backups.${code}`), code).toBe(
				"string",
			);
		}
	});
});
