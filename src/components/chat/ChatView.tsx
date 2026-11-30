import { ChatComposer } from './ChatComposer.tsx'
import { MessageList } from './MessageList.tsx'

export function ChatView() {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <MessageList />
      <div className="mx-auto w-full max-w-3xl shrink-0 px-3 pb-3">
        <ChatComposer />
      </div>
    </div>
  )
}
