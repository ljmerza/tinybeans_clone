import { useMutation, useQueryClient } from "@tanstack/react-query";

/**
 * A mutation with the usual toasts (full i18n keys; the API's own message wins
 * when it sends one) that refreshes `queryKey` once it settles.
 */
export function useRefreshingMutation<TInput, TResult>(
	queryKey: readonly unknown[],
	mutationFn: (input: TInput) => Promise<TResult>,
	toastKeys: { success?: string; error: string },
) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn,
		meta: {
			toast: {
				useResponseMessages: true,
				...(toastKeys.success ? { success: { key: toastKeys.success } } : {}),
				error: { key: toastKeys.error },
			},
		},
		onSettled: () => {
			void queryClient.invalidateQueries({ queryKey });
		},
	});
}
