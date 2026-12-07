import { createQueryKeyFactory } from "@/lib/query/queryKeys";

const driveBackupKeysFactory = createQueryKeyFactory(["driveBackup"] as const);

export const driveBackupKeys = {
	all: () => driveBackupKeysFactory.root(),
	drive: (circleId: number | string) =>
		driveBackupKeysFactory.tag("drive", String(circleId)),
};
