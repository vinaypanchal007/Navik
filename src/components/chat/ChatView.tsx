import { useActiveConversation } from '../../hooks/useActiveConversation.ts'
import { ChatComposer } from './ChatComposer.tsx'
import { MessageList } from './MessageList.tsx'
import { WelcomePanel } from './WelcomePanel.tsx'

export function ChatView() {
  const conversation = useActiveConversation()
  const hasMessages = (conversation?.messages.length ?? 0) > 0

  if (!hasMessages) {
    return (
      <div className="h-full overflow-y-auto">
        <div className="mx-auto flex min-h-full w-full max-w-2xl flex-col justify-center px-6 py-10">
          <WelcomePanel />
          <ChatComposer variant="hero" />
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <MessageList />
      <div className="mx-auto w-full max-w-3xl px-4 pb-4">
        <ChatComposer />
      </div>
    </div>
  )
}
