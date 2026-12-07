import { createQueryKeyFactory } from "@/lib/query/queryKeys";

const circleExportKeysFactory = createQueryKeyFactory([
	"circleExport",
] as const);

export const circleExportKeys = {
	all: () => circleExportKeysFactory.root(),
	exports: (circleId: number | string) =>
		circleExportKeysFactory.tag("exports", String(circleId)),
	imports: (circleId: number | string) =>
		circleExportKeysFactory.tag("imports", String(circleId)),
};
