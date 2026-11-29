import { useAppStore } from '../store/useAppStore.ts'

export function useActiveConversation() {
  return useAppStore((state) =>
    state.conversations.find((chat) => chat.id === state.activeConversationId) ?? null,
  )
}
