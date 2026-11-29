export type AppView = 'chat' | 'workspace'
export type AssistantMode = 'chat' | 'agent'

export type ModelId = string

export interface ModelOption {
  id: ModelId
  label: string
  detail: string
  contextWindow?: number | null
  maxCompletionTokens?: number | null
}

export interface CodeCitation {
  source_id: string
  project_id: string
  path: string
  start_line: number
  end_line: number
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  createdAt: string
  attachments: string[]
  citations?: CodeCitation[]
  requestId?: string
  status?: 'streaming' | 'incomplete' | 'complete'
}

export interface Conversation {
  id: string
  title: string
  selectedModel: ModelId
  createdAt: string
  updatedAt: string
  projectId: string | null
  messages: ChatMessage[]
  messagesTotal: number
  messagesLoaded: number
}

export interface Project {
  id: string
  name: string
  description: string
  workspacePath: string | null
  createdAt: string
  updatedAt: string
}

export interface AppSettings {
  profile_id: string
  theme: 'dark' | 'light' | 'system'
  selected_model: ModelId
  preferences: {
    editor_font_size: number
    enter_to_send: boolean
    project_catalog_initialized: boolean
    workspace_mcp_enabled: boolean
  }
  updated_at: string
}

export interface TreeItem {
  id: string
  name: string
  kind: 'file' | 'folder'
  children?: TreeItem[]
}

export interface WorkspaceFile {
  projectId?: string
  id: string
  name: string
  path: string
  language: string
  content: string
  originalContent?: string
  contentHash?: string
  unsaved?: boolean
}

export interface ActivityEvent {
  id: string
  time: string
  label: string
}

export interface ModifiedFile {
  path: string
  change: 'Added' | 'Edited'
}

export interface DemoActivity {
  task: string
  summary: string
  progress: number
  status: 'Idle' | 'In progress' | 'Complete'
  events: ActivityEvent[]
  files: ModifiedFile[]
}

export interface TerminalLine {
  id: string
  kind: 'input' | 'note' | 'system'
  text: string
}
