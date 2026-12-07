import { createQueryKeyFactory } from "@/lib/query/queryKeys";

const driveBackupKeysFactory = createQueryKeyFactory(["driveBackup"] as const);

export const driveBackupKeys = {
	all: () => driveBackupKeysFactory.root(),
	drive: (circleId: number | string) =>
		driveBackupKeysFactory.tag("drive", String(circleId)),
	exports: (circleId: number | string) =>
		driveBackupKeysFactory.tag("exports", String(circleId)),
	imports: (circleId: number | string) =>
		driveBackupKeysFactory.tag("imports", String(circleId)),
};
