import { create } from 'zustand'
import { useAuthStore } from './useAuthStore.ts'
import { MODELS } from '../data/models.ts'
import {
  FILE_TREES,
  INITIAL_EXPANDED,
  INITIAL_FILES,
  PROJECTS as SAMPLE_PROJECTS,
} from '../data/workspace.ts'
import {
  createConversation as apiCreateConversation,
  createProject as apiCreateProject,
  deleteConversation as apiDeleteConversation,
  deleteProject as apiDeleteProject,
  getConversation as apiGetConversation,
  getSettings as apiGetSettings,
  listModels as apiListModels,
  listOlderMessages as apiListOlderMessages,
  listConversations as apiListConversations,
  listProjects as apiListProjects,
  patchConversation as apiPatchConversation,
  patchProject as apiPatchProject,
  patchSettings as apiPatchSettings,
  streamAgent as apiStreamAgent,
  cancelAgent as apiCancelAgent,
  getWorkspaceTree as apiGetWorkspaceTree,
  createWorkspaceFile,
  createWorkspaceDirectory,
  deleteWorkspaceEntry,
  readWorkspaceFile as apiReadWorkspaceFile,
  saveWorkspaceFile as apiSaveWorkspaceFile,
  approveAgentEdit as apiApproveAgentEdit,
  decideAgentValidation,
  rejectAgentEdit as apiRejectAgentEdit,
  ApiRequestError,
} from '../lib/api.ts'
import type { AgentStreamEvent } from '../lib/api.ts'
import { titleFromContent } from '../lib/format.ts'
import type {
  AppSettings,
  ChatMessage,
  CodeCitation,
  Conversation,
  ModelId,
  ModelOption,
  Project,
  TerminalLine,
  WorkspaceFile,
  TreeItem,
} from '../types/index.ts'

interface AppState {
  sidebarCollapsed: boolean
  mobileNavOpen: boolean
  activityOpen: boolean
  settingsOpen: boolean
  modelId: ModelId
  editorFontSize: number
  enterToSend: boolean
  settings: AppSettings | null
  initialized: boolean
  isLoading: boolean
  isCreating: boolean
  isSending: boolean
  isLoadingOlder: boolean
  isSavingProject: boolean
  generationConversationId: string | null
  models: ModelOption[]
  defaultModelId: ModelId
  modelLoadError: string | null
  error: string | null
  conversations: Conversation[]
  activeConversationId: string
  projects: Project[]
  activeProjectId: string
  activeProjectTemplateId: string
  trees: typeof FILE_TREES
  files: WorkspaceFile[]
  openFileByProject: Record<string, string | null>
  expandedFolderIds: string[]
  terminalLines: TerminalLine[]
  draft: string
  attachments: string[]
  pendingMessage: {
    conversationId: string
    projectId?: string
    content: string
    attachments: string[]
    requestId: string
  } | null
  expiredValidation: { conversationId: string; requestId: string; path: string } | null
  activeAgentRunId: string | null
  agentStatus: string
  agentIteration: number
  agentTasks: Array<{ id: string; title: string; status: string }>
  agentActivity: Array<{ id: string; label: string; time: string }>
  agentTokenUsage: {
    promptTokens: number
    completionTokens: number
    totalTokens: number
    remainingTokens: number
    requests: number
    source: 'actual' | 'estimated'
  }
  workspaceTrees: Record<string, TreeItem[]>
  pendingAgentApprovals: Array<{ approvalId: string; projectId: string; runId: string; path: string; diff: string; expiresAt?: string; validation?: boolean; proposedContent?: string; expectedHash?: string; deletion?: 'file' | 'folder' }>
  processingApprovalIds: string[]
  refreshWorkspace: (projectId?: string) => Promise<void>
  approveAgentEdit: (approvalId: string) => Promise<void>
  rejectAgentEdit: (approvalId: string) => Promise<void>
  saveFile: (id: string) => Promise<void>
  createWorkspaceEntry: (path: string, kind: 'file' | 'folder') => Promise<void>
  deleteEntry: (id: string, kind: 'file' | 'folder') => Promise<void>
  collapseFolders: () => void
  initialize: () => Promise<void>
  retryInitialize: () => Promise<void>
  clearError: () => void
  toggleSidebar: () => void
  setMobileNavOpen: (open: boolean) => void
  toggleActivity: () => void
  setSettingsOpen: (open: boolean) => void
  setModelId: (modelId: ModelId) => void
  setEditorFontSize: (size: number) => void
  setEnterToSend: (enabled: boolean) => void
  setWorkspaceMcpEnabled: (enabled: boolean) => Promise<boolean>
  setDraft: (draft: string) => void
  addAttachments: (names: string[]) => void
  removeAttachment: (name: string) => void
  createChat: () => Promise<void>
  selectChat: (id: string) => Promise<void>
  renameChat: (id: string, title: string) => Promise<void>
  deleteChat: (id: string) => Promise<void>
  sendMessage: () => Promise<void>
  retryMessage: (conversationId: string, requestId: string) => Promise<void>
  stopGeneration: () => void
  loadOlderMessages: () => Promise<void>
  createProject: (name: string, description: string) => Promise<boolean>
  renameProject: (id: string, name: string, description: string) => Promise<void>
  deleteProject: (id: string) => Promise<boolean>
  selectProject: (id: string, loadConversation?: boolean) => void
  selectFile: (id: string, citation?: CodeCitation) => Promise<void>
  citationLocation?: CodeCitation
  closeFile: () => void
  toggleFolder: (id: string) => void
  updateFileContent: (id: string, content: string, projectId?: string) => void
  submitTerminalLine: (command: string) => void
}

function line(kind: TerminalLine['kind'], text: string): TerminalLine {
  return { id: crypto.randomUUID(), kind, text }
}

function projectTemplate(project: Project | undefined): string {
  if (project?.name === 'api-service') return 'proj-api'
  return 'proj-web'
}

let activeConversationLoad = 0
let activeCitationOpen = 0
let settingsQueue: Promise<void> = Promise.resolve()
let generationController: AbortController | null = null

function persistSettings(
  values: Parameters<typeof apiPatchSettings>[0],
  set: (partial: Partial<AppState>) => void,
): Promise<boolean> {
  const owner = useAuthStore.getState().user?.id
  const isCurrentUser = () => Boolean(owner) && useAuthStore.getState().user?.id === owner
  const task = settingsQueue.then(() => isCurrentUser() ? apiPatchSettings(values) : null)
  const saved = task.then(
    (settings) => {
      if (!settings || !isCurrentUser()) return false
      set({ settings })
      return true
    },
    (error: unknown) => {
      if (isCurrentUser()) set({ error: error instanceof Error ? error.message : 'Settings could not be saved.' })
      return false
    },
  )
  settingsQueue = saved.then(() => undefined)
  return saved
}

function reportError(set: (partial: Partial<AppState>) => void, error: unknown): void {
  set({ error: error instanceof Error ? error.message : 'The request could not be completed.' })
}

function sortConversations(conversations: Conversation[]): Conversation[] {
  return [...conversations].sort(
    (left, right) => Date.parse(right.updatedAt) - Date.parse(left.updatedAt),
  )
}

function mergeMessages(...groups: ChatMessage[][]): ChatMessage[] {
  const unique = new Map<string, ChatMessage>()
  for (const message of groups.flat()) unique.set(message.id, message)
  return [...unique.values()].sort(
    (left, right) =>
      Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id),
  )
}

function validModelId(state: AppState, preferred?: string | null): string {
  const preferredId = preferred ?? state.modelId
  return (
    state.models.find((model) => model.id === preferredId)?.id ??
    state.models.find((model) => model.id === state.defaultModelId)?.id ??
    state.models[0]?.id ??
    preferredId ??
    ''
  )
}

function workspaceConversation(state: AppState, projectId: string): Partial<AppState> {
  const current = state.conversations.find(chat => chat.id === state.activeConversationId)
  const next = current?.projectId === (projectId || null) ? current
    : state.conversations.find(chat => chat.projectId === (projectId || null))
  return {
    ...(state.activeConversationId !== (next?.id ?? '') ? {
      activeConversationId: next?.id ?? '',
      modelId: validModelId(state, next?.selectedModel),
      draft: '',
      attachments: [],
    } : {}),
  }
}

type StoreSetter = (
  partial: Partial<AppState> | ((state: AppState) => Partial<AppState>),
) => void
type StoreGetter = () => AppState

async function consumeAgentStream(
  set: StoreSetter,
  get: StoreGetter,
  request: {
    conversationId: string
    projectId?: string
    activeFile?: string
    content: string
    requestId: string
    modelId: ModelId
    attachments: string[]
  },
): Promise<void> {
  const controller = new AbortController()
  generationController = controller
  let finalText = ''
  let citations: CodeCitation[] = []
  let completed = false
  let currentRunId: string | null = null
  let lastSequence = 0
  const now = Date.now()
  const user: ChatMessage = {
    id: `user:${request.requestId}`, role: 'user', content: request.content, attachments: request.attachments,
    requestId: request.requestId, createdAt: new Date(now).toISOString(), status: 'complete',
  }
  const assistant: ChatMessage = {
    id: `agent:${request.requestId}`, role: 'assistant', content: '', attachments: [],
    requestId: request.requestId, createdAt: new Date(now + 1).toISOString(), status: 'streaming',
  }
  set((state) => ({
    pendingMessage: null,
    expiredValidation: state.expiredValidation?.conversationId === request.conversationId ? null : state.expiredValidation,
    conversations: state.conversations.map(conversation => conversation.id === request.conversationId ? {
      ...conversation,
      title: conversation.title === 'New chat' ? titleFromContent(request.content, 'New chat') : conversation.title,
      messages: [...conversation.messages, user, assistant],
    } : conversation),
    isSending: true,
    generationConversationId: request.conversationId,
    agentStatus: 'Running',
    agentActivity: [],
    agentTasks: [],
    activeAgentRunId: null,
    agentTokenUsage: {
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
      remainingTokens: 0,
      requests: 0,
      source: 'estimated',
    },
    pendingAgentApprovals: [],
    processingApprovalIds: [],
    error: null,
  }))

  const addActivity = (label: string) =>
    set((state) => ({
      agentActivity: [
        ...state.agentActivity,
        { id: crypto.randomUUID(), label, time: new Date().toLocaleTimeString() },
      ].slice(-100),
    }))

  try {
    await apiStreamAgent(
      {
        conversationId: request.conversationId,
        projectId: request.projectId,
        activeFile: request.activeFile,
        message: request.content,
        selectedModel: request.modelId,
        requestId: request.requestId,
        attachments: request.attachments,
      },
      controller.signal,
      (event: AgentStreamEvent) => {
        if (generationController !== controller || controller.signal.aborted) return
        const runId = event.data.run_id
        if (currentRunId && runId !== currentRunId) return
        if (!currentRunId) currentRunId = runId
        const sequence = event.data.sequence ?? 0
        if (sequence && sequence <= lastSequence) return
        if (sequence) lastSequence = sequence
        if (runId) set({ activeAgentRunId: runId })
        const payload = event.data.data
        if (event.event === 'agent_started') {
          addActivity('Assistant started')
        } else if (event.event === 'iteration_started') {
          set({ agentIteration: Number(payload.iteration ?? 0) })
          addActivity(`Preparing iteration ${String(payload.iteration ?? '')}`)
        } else if (event.event === 'tool_call_started') {
          addActivity(`Executing ${String(payload.name ?? 'tool')}`)
        } else if (event.event === 'tool_call_completed') {
          addActivity(`Tool completed: ${JSON.stringify(payload.result)}`)
        } else if (event.event === 'validation_started') {
          addActivity(payload.retest ? 'Retest running' : 'Validation running')
        } else if (event.event === 'validation_finished') {
          addActivity(`${payload.retest ? 'Retest' : 'Validation'} ${String(payload.status ?? 'finished')}`)
        } else if (event.event === 'correction_attempt') {
          addActivity(`Correction attempt ${String(payload.attempt)} of ${String(payload.limit)}`)
        } else if (event.event === 'tool_call_failed') {
          addActivity(`Tool failed: ${JSON.stringify(payload.error)}`)
        } else if (event.event === 'plan_updated') {
          const tasks = Array.isArray(payload.tasks)
            ? payload.tasks as Array<{ id: string; title: string; status: string }>
            : []
          set({ agentTasks: tasks })
          addActivity('Task plan updated')
        } else if (event.event === 'response_delta') {
          finalText = String(payload.content ?? '')
          citations = Array.isArray(payload.citations) ? payload.citations as CodeCitation[] : []
          addActivity('Final response generated')
        } else if (event.event === 'agent_completed') {
          completed = true
          set({ agentStatus: 'Completed' })
          addActivity('Agent completed')
        } else if (event.event === 'agent_cancelled') {
          set({ agentStatus: 'Cancelled' })
          addActivity('Agent cancelled')
        } else if (event.event === 'agent_limit_reached') {
          set({
            agentStatus: 'Limit reached',
            error: String(payload.message ?? 'The agent reached an execution limit.'),
          })
          addActivity('Agent limit reached')
        } else if (event.event === 'token_usage_updated') {
          set({
            agentTokenUsage: {
              promptTokens: Number(payload.prompt_tokens ?? 0),
              completionTokens: Number(payload.completion_tokens ?? 0),
              totalTokens: Number(payload.total_tokens ?? 0),
              remainingTokens: Number(payload.remaining_tokens ?? 0),
              requests: Number(payload.llm_requests ?? 0),
              source: payload.source === 'actual' ? 'actual' : 'estimated',
            },
          })
        } else if (event.event === 'approval_required') {
          set((state) => ({
            activityOpen: true,
            pendingAgentApprovals: [
              ...state.pendingAgentApprovals.filter((item) => item.approvalId !== String(payload.approval_id)),
              {
                approvalId: String(payload.approval_id),
                projectId: String(payload.project_id),
                runId,
                path: String(payload.path),
                expiresAt: typeof payload.expires_at === 'string' ? payload.expires_at : undefined,
                proposedContent: typeof payload.proposed_content === 'string' ? payload.proposed_content : undefined,
                expectedHash: typeof payload.expected_content_hash === 'string' ? payload.expected_content_hash : undefined,
                deletion: payload.operation === 'delete_directory' ? 'folder' : payload.operation === 'delete_file' ? 'file' : undefined,
                diff: payload.kind === 'application_validation'
                  ? JSON.stringify({
                    profile: payload.profile,
                    runtime: payload.runtime,
                    argv: payload.argv,
                    working_directory: '/workspace',
                    timeout_seconds: payload.timeout_seconds,
                    sandbox: 'Offline',
                  }, null, 2)
                  : String(payload.diff ?? ''),
                validation: payload.kind === 'application_validation',
              },
            ],
          }))
          const action = payload.kind === 'application_validation'
            ? (payload.retest ? 'Retest approval required' : 'Validation approval required')
            : payload.operation === 'delete_directory' || payload.operation === 'delete_file'
              ? 'Deletion approval required' : 'Edit approval required'
          addActivity(`${action}: ${String(payload.path ?? '')}`)
          const projectId = String(payload.project_id)
          const path = String(payload.path)
          const openFile = get().openFileByProject[projectId] || undefined
          if (typeof payload.proposed_content === 'string' && get().activeProjectId === projectId
              && openFile !== path && openFile === request.activeFile) void get().selectFile(path)
        } else if (
          event.event === 'approval_granted'
          || event.event === 'approval_rejected'
          || event.event === 'approval_expired'
        ) {
          const approvalId = String(payload.approval_id ?? '')
          set((state) => ({
            ...(event.event === 'approval_expired' && payload.kind === 'application_validation' ? {
              expiredValidation: {
                conversationId: request.conversationId,
                requestId: request.requestId,
                path: String(payload.path ?? ''),
              },
            } : {}),
            pendingAgentApprovals: state.pendingAgentApprovals.filter(
              (approval) => approval.approvalId !== approvalId
                || (event.event === 'approval_granted' && state.processingApprovalIds.includes(approvalId)),
            ),
          }))
          addActivity(
            event.event === 'approval_granted'
              ? 'Approval granted'
              : event.event === 'approval_expired'
                ? 'Approval expired'
                : 'Approval rejected',
          )
        } else if (
          event.event === 'file_created'
          || event.event === 'file_modified'
          || event.event === 'directory_created'
        ) {
          const projectId = String(payload.project_id ?? '')
          if (projectId) void get().refreshWorkspace(projectId)
          addActivity(event.event.replaceAll('_', ' '))
        } else if (event.event === 'agent_error') {
          set({
            agentStatus: 'Failed',
            error: String(payload.message ?? 'The agent execution failed.'),
          })
          addActivity('Agent error')
        }
      },
    )
    if (generationController !== controller || controller.signal.aborted) return
    if (completed && finalText) {
      const saved = await apiGetConversation(request.conversationId)
      if (generationController !== controller || controller.signal.aborted) return
      set((state) => ({ conversations: sortConversations(state.conversations.map(c => c.id === saved.id ? saved : c)), pendingMessage: null }))
    } else if (!get().error) {
      set({ error: 'Response did not complete. Send a new request after checking the activity panel.' })
    }
  } catch (error) {
    if (generationController === controller && !controller.signal.aborted) {
      set({ agentStatus: 'Failed' })
      reportError(set, error)
    }
  } finally {
    if (generationController === controller) {
      generationController = null
      set((state) => ({ isSending: false, generationConversationId: null,
        pendingAgentApprovals: state.pendingAgentApprovals.filter(
          approval => !approval.validation || approval.runId !== currentRunId,
        ),
        conversations: state.conversations.map(c => c.id === request.conversationId ? {...c, messages: c.messages.map(m => m.id === `agent:${request.requestId}` && m.status === 'streaming' ? {...m, content: finalText, citations: completed ? citations : [], status: completed ? 'complete' : 'incomplete'} : m)} : c),
      }))
    }
  }
}

export const useAppStore = create<AppState>((set, get) => ({
  sidebarCollapsed: false,
  mobileNavOpen: false,
  activityOpen: false,
  settingsOpen: false,
  modelId: MODELS[0].id,
  editorFontSize: 14,
  enterToSend: true,
  settings: null,
  initialized: false,
  isLoading: false,
  isCreating: false,
  isSending: false,
  isLoadingOlder: false,
  isSavingProject: false,
  generationConversationId: null,
  models: [],
  defaultModelId: '',
  modelLoadError: null,
  error: null,
  conversations: [],
  activeConversationId: '',
  projects: [],
  activeProjectId: '',
  activeProjectTemplateId: 'proj-web',
  trees: FILE_TREES,
  files: structuredClone(INITIAL_FILES),
  openFileByProject: {},
  expandedFolderIds: [...INITIAL_EXPANDED],
  terminalLines: [
    line('note', 'Phase 1 preview. Commands are not executed.'),
    line('system', 'workspace ready'),
  ],
  draft: '',
  attachments: [],
  pendingMessage: null,
  expiredValidation: null,
  activeAgentRunId: null,
  agentStatus: 'Idle',
  agentIteration: 0,
  agentTasks: [],
  agentActivity: [],
  agentTokenUsage: {
    promptTokens: 0,
    completionTokens: 0,
    totalTokens: 0,
    remainingTokens: 0,
    requests: 0,
    source: 'estimated',
  },
  workspaceTrees: {},
  pendingAgentApprovals: [],
  processingApprovalIds: [],

  initialize: async () => {
    if (get().initialized || get().isLoading) return
    const owner = useAuthStore.getState().user
    if (!owner) return
    set({ isLoading: true, error: null })

    try {
      const [settings, loadedProjects, loadedConversations] = await Promise.all([
        apiGetSettings(),
        apiListProjects(),
        apiListConversations(),
      ])
      let modelCatalog: { models: ModelOption[]; defaultModel: ModelId } = {
        models: [],
        defaultModel: settings.selected_model,
      }
      let modelLoadError: string | null = null
      try {
        modelCatalog = await apiListModels()
      } catch (error) {
        modelLoadError = error instanceof Error ? error.message : 'Models could not be loaded.'
      }
      if (useAuthStore.getState().user !== owner) return
      let projects = loadedProjects
      let savedSettings = settings

      if (!settings.preferences.project_catalog_initialized) {
        if (projects.length === 0) {
          projects = await Promise.all(
            SAMPLE_PROJECTS.map((project) =>
              apiCreateProject({
                name: project.name,
                description: project.description,
              }),
            ),
          )
        }
        savedSettings = await apiPatchSettings({
          preferences: { project_catalog_initialized: true },
        })
      }

      if (useAuthStore.getState().user !== owner) return
      const conversations = loadedConversations
      const activeProject = projects[0]
      const selectedModel = modelCatalog.models.find((model) => model.id === savedSettings.selected_model)?.id ?? modelCatalog.defaultModel
      set({
        settings: savedSettings,
        projects,
        activeProjectId: activeProject?.id ?? '',
        activeProjectTemplateId: projectTemplate(activeProject),
        activeConversationId: '',
        conversations: sortConversations(conversations),
        modelId: selectedModel,
        models: modelCatalog.models,
        defaultModelId: modelCatalog.defaultModel,
        modelLoadError,
        editorFontSize: savedSettings.preferences.editor_font_size,
        enterToSend: savedSettings.preferences.enter_to_send,
        openFileByProject: Object.fromEntries(
          projects.map((project) => [
            project.id,
            projectTemplate(project) === 'proj-api' ? 'api-main' : 'web-app',
          ]),
        ),
        initialized: true,
        isLoading: false,
        error: null,
      })
      if (activeProject) void get().refreshWorkspace(activeProject.id)
    } catch (error) {
      if (useAuthStore.getState().user !== owner) return
      reportError(set, error)
      set({ initialized: false, isLoading: false })
    }
  },

  retryInitialize: async () => {
    set({ initialized: false, isLoading: false, error: null })
    await get().initialize()
  },
  clearError: () => set({ error: null }),
  toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
  setMobileNavOpen: (mobileNavOpen) => set({ mobileNavOpen }),
  toggleActivity: () => set((state) => ({ activityOpen: !state.activityOpen })),
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),
  setModelId: (modelId) => {
    const validModel = get().models.find((model) => model.id === modelId)?.id
    if (!validModel) return
    set({ modelId: validModel })
    persistSettings({ selected_model: validModel }, set)
    const activeId = get().activeConversationId
    if (activeId) {
      void apiPatchConversation(activeId, { selectedModel: validModel })
        .then((updated) => {
          set((state) => ({
            conversations: state.conversations.map((conversation) =>
              conversation.id === activeId ? { ...conversation, ...updated } : conversation,
            ),
          }))
        })
        .catch((error: unknown) => reportError(set, error))
    }
  },
  setEditorFontSize: (editorFontSize) => {
    set({ editorFontSize })
    persistSettings({ preferences: { editor_font_size: editorFontSize } }, set)
  },
  setEnterToSend: (enterToSend) => {
    set({ enterToSend })
    persistSettings({ preferences: { enter_to_send: enterToSend } }, set)
  },
  setWorkspaceMcpEnabled: (workspace_mcp_enabled) =>
    persistSettings({ preferences: { workspace_mcp_enabled } }, set),
  setDraft: (draft) => set({ draft }),
  addAttachments: (names) =>
    set((state) => ({
      attachments: [...state.attachments, ...names.filter((name) => name.trim())],
    })),
  removeAttachment: (name) =>
    set((state) => ({
      attachments: state.attachments.filter((item) => item !== name),
    })),

  createChat: async () => {
    if (get().isCreating) return
    const projectId = get().activeProjectId
    set({ isCreating: true, error: null })
    try {
      const selectedModel = validModelId(get())
      set({ modelId: selectedModel })
      const chat = await apiCreateConversation({
        selectedModel,
        projectId: projectId || null,
      })
      set((state) => ({
        conversations: [chat, ...state.conversations],
        ...(state.activeProjectId === projectId ? {
          activeConversationId: chat.id,
          activityOpen: true,
          draft: '',
          attachments: [],
          mobileNavOpen: false,
        } : {}),
      }))
    } catch (error) {
      reportError(set, error)
    } finally {
      set({ isCreating: false })
    }
  },

  selectChat: async (id) => {
    const projectId = get().conversations.find(chat => chat.id === id)?.projectId
    if (projectId && projectId !== get().activeProjectId && get().projects.some(project => project.id === projectId)) {
      get().selectProject(projectId, false)
    }
    const loadId = ++activeConversationLoad
    set({
      activeConversationId: id,
      activityOpen: true,
      draft: '',
      attachments: [],
      mobileNavOpen: false,
      isLoading: true,
      error: null,
    })
    try {
      const conversation = await apiGetConversation(id)
      if (loadId !== activeConversationLoad) return
      set((state) => ({
        conversations: sortConversations(
          state.conversations.map((item) =>
            item.id === id
              ? {
                  ...conversation,
                  messages: mergeMessages(
                    conversation.messages,
                    item.messages.filter(message => (
                      message.status === 'streaming' || message.status === 'incomplete'
                      || (message.role === 'user' && message.id.startsWith('user:'))
                    ) && !conversation.messages.some(saved => saved.role === message.role && saved.requestId === message.requestId)),
                  ),
                }
              : item,
          ),
        ),
        modelId: validModelId(state, conversation.selectedModel),
        isLoading: false,
      }))
    } catch (error) {
      if (loadId === activeConversationLoad) {
        reportError(set, error)
        set({ isLoading: false })
      }
    }
  },

  renameChat: async (id, title) => {
    const cleanTitle = title.trim()
    if (!cleanTitle) return
    try {
      const updated = await apiPatchConversation(id, { title: cleanTitle })
      set((state) => ({
        conversations: sortConversations(
          state.conversations.map((conversation) =>
            conversation.id === id ? { ...conversation, ...updated } : conversation,
          ),
        ),
        error: null,
      }))
    } catch (error) {
      reportError(set, error)
    }
  },

  deleteChat: async (id) => {
    try {
      await apiDeleteConversation(id)
      const remaining = get().conversations.filter((conversation) => conversation.id !== id)
      const deletingActive = get().activeConversationId === id
      const projectId = get().activeProjectId || null
      const next = deletingActive ? remaining.find(chat => chat.projectId === projectId) : undefined
      set({
        conversations: remaining,
        ...(deletingActive ? { activeConversationId: '', draft: '', attachments: [] } : {}),
        error: null,
      })
      if (next) await get().selectChat(next.id)
    } catch (error) {
      reportError(set, error)
    }
  },

  sendMessage: async () => {
    if (get().isSending || get().isCreating) return
    const projectId = get().activeProjectId || undefined
    const activeFile = projectId ? get().openFileByProject[projectId] || undefined : undefined
    const content = get().draft.trim()
    const attachments = [...get().attachments]
    if (!content) return

    const selectedModel = validModelId(get())
    if (!selectedModel) {
      set({ error: 'No chat-capable model is currently available. Refresh the model list.' })
      return
    }
    const owner = useAuthStore.getState().user
    const initialConversationId = get().activeConversationId
    const requestId = crypto.randomUUID()
    set({
      error: null, modelId: selectedModel, isSending: true, draft: '', attachments: [],
      pendingMessage: { conversationId: initialConversationId, projectId, content, attachments, requestId },
    })
    try {
      let conversationId = get().activeConversationId
      let conversation = get().conversations.find((item) => item.id === conversationId)
      if (!conversation || (projectId && conversation.projectId !== projectId)) {
        conversation = await apiCreateConversation({
          selectedModel,
          projectId: projectId ?? null,
        })
        if (useAuthStore.getState().user !== owner) return
        conversationId = conversation.id
        set((state) => ({
          conversations: [conversation!, ...state.conversations],
          ...(state.activeProjectId === (projectId ?? '') && state.activeConversationId === initialConversationId
            ? { activeConversationId: conversationId } : {}),
        }))
      }
      await consumeAgentStream(set, get, { conversationId, projectId, activeFile, content, attachments, requestId, modelId: selectedModel })
    } catch (error) {
      if (useAuthStore.getState().user !== owner) return
      reportError(set, error)
      set(state => ({
        isSending: false, pendingMessage: null,
        ...(state.activeProjectId === (projectId ?? '') && state.activeConversationId === initialConversationId
          ? { draft: state.draft ? `${content}\n\n${state.draft}` : content,
              attachments: [...new Set([...attachments, ...state.attachments])] } : {}),
      }))
    }
  },

  retryMessage: async (conversationId, requestId) => {
    if (get().isSending) return
    const conversation = get().conversations.find((item) => item.id === conversationId)
    const userMessage = conversation?.messages.find(
      (message) => message.role === 'user' && message.requestId === requestId,
    )
    if (!conversation || !userMessage) return
    const request = {
      conversationId,
      projectId: conversation.projectId || undefined,
      activeFile: conversation.projectId ? get().openFileByProject[conversation.projectId] || undefined : undefined,
      content: userMessage.content,
      attachments: userMessage.attachments,
      requestId,
      modelId: validModelId(get(), get().activeConversationId === conversationId ? undefined : conversation.selectedModel),
    }
    // Failed agent runs are immutable; a deliberate retry is a new request.
    await consumeAgentStream(set, get, { ...request, requestId: crypto.randomUUID() })
  },

  stopGeneration: () => {
    const runId = get().activeAgentRunId
    const owner = useAuthStore.getState().user
    if (runId) {
      void apiCancelAgent(runId).catch((error: unknown) => {
        if (useAuthStore.getState().user === owner) reportError(set, error)
      })
    }
    generationController?.abort()
  },

  loadOlderMessages: async () => {
    const conversationId = get().activeConversationId
    const conversation = get().conversations.find((item) => item.id === conversationId)
    if (!conversation || get().isLoadingOlder || conversation.messagesLoaded >= conversation.messagesTotal) return
    set({ isLoadingOlder: true })
    try {
      const page = await apiListOlderMessages(conversationId, conversation.messagesLoaded)
      set((state) => ({
        conversations: state.conversations.map((item) =>
        item.id === conversationId
          ? {
              ...item,
              messages: mergeMessages(item.messages, page.items),
              messagesTotal: page.total,
              messagesLoaded: Math.min(item.messagesLoaded + page.items.length, page.total),
            }
          : item,
        ),
      }))
    } catch (error) {
      reportError(set, error)
    } finally {
      set({ isLoadingOlder: false })
    }
  },

  createProject: async (name, description) => {
    const owner = useAuthStore.getState().user
    if (!owner || get().isSavingProject) return false
    set({ isSavingProject: true })
    try {
      const project = await apiCreateProject({ name, description })
      if (useAuthStore.getState().user !== owner) return false
      set((state) => ({
        projects: [...state.projects, project],
        openFileByProject: { ...state.openFileByProject, [project.id]: null },
        error: null,
      }))
      get().selectProject(project.id)
      return true
    } finally {
      set({ isSavingProject: false })
    }
  },

  renameProject: async (id, name, description) => {
    try {
      const project = await apiPatchProject(id, { name, description })
      set((state) => ({
        projects: state.projects.map((item) => (item.id === id ? project : item)),
        activeProjectTemplateId:
          state.activeProjectId === id ? projectTemplate(project) : state.activeProjectTemplateId,
        error: null,
      }))
    } catch (error) {
      reportError(set, error)
    }
  },

  deleteProject: async (id) => {
    const owner = useAuthStore.getState().user
    if (!owner || !get().projects.some(project => project.id === id)) return false
    await apiDeleteProject(id)
    if (useAuthStore.getState().user !== owner) return false
    const wasActive = get().activeProjectId === id
    const remaining = get().projects.filter(project => project.id !== id)
    set((state) => ({
      projects: remaining,
      ...(wasActive ? workspaceConversation(state, remaining[0]?.id ?? '') : {}),
      activeProjectId: wasActive ? (remaining[0]?.id ?? '') : state.activeProjectId,
      activeProjectTemplateId: wasActive ? projectTemplate(remaining[0]) : state.activeProjectTemplateId,
      conversations: state.conversations.map(conversation =>
        conversation.projectId === id ? { ...conversation, projectId: null } : conversation,
      ),
      files: state.files.filter(file => file.projectId !== id),
      workspaceTrees: Object.fromEntries(Object.entries(state.workspaceTrees).filter(([key]) => key !== id)),
      openFileByProject: Object.fromEntries(Object.entries(state.openFileByProject).filter(([key]) => key !== id)),
      pendingAgentApprovals: state.pendingAgentApprovals.filter(approval => approval.projectId !== id),
      error: null,
    }))
    if (wasActive) {
      if (get().isSending) get().stopGeneration()
      if (remaining[0]) void get().refreshWorkspace(remaining[0].id)
    }
    return true
  },

  selectProject: (id, loadConversation = true) => {
    const previousConversationId = get().activeConversationId
    const project = get().projects.find((item) => item.id === id)
    if (get().isSending && get().activeProjectId !== id) get().stopGeneration()
    set((state) => ({
      activeProjectId: id,
      ...workspaceConversation(state, id),
      activeProjectTemplateId: projectTemplate(project),
      openFileByProject: {
        ...state.openFileByProject,
        [id]:
          state.openFileByProject[id] ??
          (projectTemplate(project) === 'proj-api' ? 'api-main' : projectTemplate(project) === 'proj-web' ? 'web-app' : null),
      },
      mobileNavOpen: false,
      pendingAgentApprovals: [],
    }))
    const selected = get().activeConversationId
    if (loadConversation && selected && selected !== previousConversationId) void get().selectChat(selected)
    void get().refreshWorkspace(id)
  },

  selectFile: async (id, citation) => {
    const navigation = ++activeCitationOpen
    const projectId = citation?.project_id ?? get().activeProjectId
    const owner = useAuthStore.getState().user
    if (citation && !get().projects.some(project => project.id === projectId)) {
      set({ error: 'The cited project is no longer available.' })
      return
    }
    const treeItem = get().workspaceTrees[projectId]?.flatMap(function flatten(item): TreeItem[] {
      return [item, ...(item.children?.flatMap(flatten) ?? [])]
    }).find((item) => item.id === id)
    const relativePath = citation?.path ?? treeItem?.id
    if (!relativePath) return
    if (!citation) set((state) => ({
      openFileByProject: { ...state.openFileByProject, [projectId]: id },
      citationLocation: undefined,
    }))
    try {
      const read = await apiReadWorkspaceFile(projectId, relativePath, true)
      if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === projectId)) return
      if (navigation !== activeCitationOpen) return
      const extension = relativePath.split('.').pop()?.toLowerCase()
      const languages: Record<string, string> = {
        html: 'html', htm: 'html', css: 'css', js: 'javascript', mjs: 'javascript', cjs: 'javascript',
        jsx: 'javascript', ts: 'typescript', tsx: 'typescript', mts: 'typescript', cts: 'typescript',
        json: 'json', py: 'python', java: 'java', c: 'c', h: 'c', cpp: 'cpp', cc: 'cpp', cxx: 'cpp',
        hpp: 'cpp', go: 'go', rs: 'rust', php: 'php', cs: 'csharp', rb: 'ruby',
        xml: 'xml', csproj: 'xml', gradle: 'groovy', kts: 'kotlin', toml: 'ini',
      }
      const language = languages[extension ?? ''] ?? 'plaintext'
      if (citation && get().activeProjectId !== projectId) get().selectProject(projectId)
      set((state) => ({
        ...(citation ? {
          ...workspaceConversation(state, projectId),
          ...(window.matchMedia('(max-width: 1023px)').matches ? { activityOpen: false } : {}),
          openFileByProject: { ...state.openFileByProject, [projectId]: id },
          citationLocation: { ...citation },
          error: null,
        } as const : {}),
        files: state.files.some(file => file.id === id && file.projectId === projectId && file.unsaved) ? state.files : [
          ...state.files.filter((file) => file.id !== id || file.projectId !== projectId),
          {
            id,
            projectId,
            name: treeItem?.name ?? relativePath.split('/').at(-1) ?? relativePath,
            path: relativePath,
            language,
            content: read.content,
            originalContent: read.content,
            contentHash: read.content_hash,
            unsaved: false,
          },
        ],
      }))
    } catch (error) {
      if (useAuthStore.getState().user === owner && (!citation || navigation === activeCitationOpen)) {
        reportError(set, citation && error instanceof ApiRequestError && error.status === 404
          ? new Error('The cited file moved, was deleted, or is no longer accessible.') : error)
      }
    }
  },

  closeFile: () => {
    const projectId = get().activeProjectId
    set((state) => ({
      openFileByProject: { ...state.openFileByProject, [projectId]: null },
      citationLocation: undefined,
    }))
  },

  toggleFolder: (id) =>
    set((state) => ({
      expandedFolderIds: state.expandedFolderIds.includes(id)
        ? state.expandedFolderIds.filter((folderId) => folderId !== id)
        : [...state.expandedFolderIds, id],
    })),

  collapseFolders: () => set({ expandedFolderIds: [] }),

  createWorkspaceEntry: async (path, kind) => {
    const projectId = get().activeProjectId
    const owner = useAuthStore.getState().user
    const created = kind === 'file'
      ? await createWorkspaceFile(projectId, path, '')
      : await createWorkspaceDirectory(projectId, path)
    if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === projectId)) return
    await get().refreshWorkspace(projectId)
    if (useAuthStore.getState().user !== owner || get().activeProjectId !== projectId) return
    const parts = created.path.split('/')
    const folders = parts.slice(0, kind === 'file' ? -1 : parts.length)
      .map((_, index) => parts.slice(0, index + 1).join('/'))
    set(state => ({ expandedFolderIds: [...new Set([...state.expandedFolderIds, ...folders])] }))
    if (kind === 'file') await get().selectFile(created.path)
  },

  deleteEntry: async (id, kind) => {
    const projectId = get().activeProjectId
    const owner = useAuthStore.getState().user
    await deleteWorkspaceEntry(projectId, id, kind)
    if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === projectId)) return
    const matches = (path: string | null | undefined) =>
      path === id || (kind === 'folder' && Boolean(path?.startsWith(`${id}/`)))
    const wasOpen = matches(get().openFileByProject[projectId])
    if (wasOpen && get().activeProjectId === projectId) ++activeCitationOpen
    set(state => ({
      files: state.files.filter(file => file.projectId !== projectId || !matches(file.id)),
      ...(wasOpen ? { openFileByProject: { ...state.openFileByProject, [projectId]: null } } : {}),
      ...(state.citationLocation?.project_id === projectId && matches(state.citationLocation.path)
        ? { citationLocation: undefined } : {}),
    }))
    await get().refreshWorkspace(projectId)
  },

  saveFile: async (id) => {
    const projectId = get().activeProjectId
    const owner = useAuthStore.getState().user
    const file = get().files.find((item) => item.id === id && item.projectId === projectId)
    if (!file || !file.contentHash) return
    try {
      const saved = await apiSaveWorkspaceFile(projectId, file.path, file.content, file.contentHash)
      if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === projectId)) return
      set((state) => ({
        files: state.files.map((item) => (
          item.id === id && item.projectId === projectId
            ? {
                ...item,
                originalContent: file.content,
                contentHash: saved.content_hash,
                unsaved: item.content !== file.content,
              }
            : item
        )),
      }))
    } catch (error) {
      reportError(set, error)
    }
  },

  updateFileContent: (id, content, projectId) =>
    set((state) => ({
      files: state.files.map((file) => (
        file.id === id && file.projectId === (projectId ?? state.activeProjectId)
          ? { ...file, content, unsaved: content !== file.originalContent }
          : file
      )),
    })),

  refreshWorkspace: async (projectId = get().activeProjectId) => {
    if (!projectId) return
    const owner = useAuthStore.getState().user
    try {
      const items = await apiGetWorkspaceTree(projectId)
      if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === projectId)) return
      const mapTree = (item: import('../lib/api.ts').WorkspaceTreeItem): TreeItem => ({
        id: item.path,
        name: item.name,
        kind: item.type === 'directory' ? 'folder' : 'file',
        children: item.children?.map(mapTree),
      })
      set((state) => ({
        workspaceTrees: {
          ...state.workspaceTrees,
          [projectId]: items.map(mapTree),
        },
      }))
    } catch (error) {
      reportError(set, error)
    }
  },

  approveAgentEdit: async (approvalId) => {
    if (get().processingApprovalIds.includes(approvalId)) return
    const approval = get().pendingAgentApprovals.find((item) => item.approvalId === approvalId)
    if (!approval) return
    const matches = (path: string | null | undefined) =>
      path === approval.path || (approval.deletion === 'folder' && Boolean(path?.startsWith(`${approval.path}/`)))
    if (approval.deletion && get().files.some(file => file.projectId === approval.projectId && file.unsaved && matches(file.path))) {
      set({ error: 'Save or close the affected unsaved files before approving deletion.' })
      return
    }
    const owner = useAuthStore.getState().user
    set((state) => ({
      processingApprovalIds: [...state.processingApprovalIds, approvalId],
      error: null,
    }))
    try {
      let savedHash: string | undefined
      if (approval.validation) {
        await decideAgentValidation(approval.projectId, approvalId, 'approve')
      } else {
        savedHash = (await apiApproveAgentEdit(approvalId)).file?.content_hash
      }
      if (useAuthStore.getState().user !== owner || !get().projects.some(project => project.id === approval.projectId)) return
      set((state) => ({
        pendingAgentApprovals: state.pendingAgentApprovals.filter((item) => item.approvalId !== approvalId),
        files: state.files.map(item => item.projectId === approval.projectId && item.path === approval.path
          && !item.unsaved && item.contentHash === approval.expectedHash && approval.proposedContent !== undefined && savedHash
          ? { ...item, content: approval.proposedContent, originalContent: approval.proposedContent, contentHash: savedHash }
          : item),
        agentActivity: [
          ...state.agentActivity,
          { id: crypto.randomUUID(), label: 'Approval granted', time: new Date().toLocaleTimeString() },
        ].slice(-100),
      }))
      if (approval.validation) return
      if (approval.deletion) {
        const open = get().openFileByProject[approval.projectId]
        const hasDraft = get().files.some(file => file.projectId === approval.projectId && file.path === open && file.unsaved)
        const close = matches(open) && !hasDraft
        if (close && get().activeProjectId === approval.projectId) ++activeCitationOpen
        set(state => ({
          files: state.files.filter(file => file.projectId !== approval.projectId || !matches(file.path) || file.unsaved),
          ...(close ? { openFileByProject: { ...state.openFileByProject, [approval.projectId]: null } } : {}),
          ...(state.citationLocation?.project_id === approval.projectId && matches(state.citationLocation.path)
            ? { citationLocation: undefined } : {}),
        }))
        await get().refreshWorkspace(approval.projectId)
        return
      }
      await get().refreshWorkspace(approval.projectId)
      const state = get()
      if (
        state.activeProjectId === approval.projectId
        && state.openFileByProject[approval.projectId] === approval.path
      ) {
        const file = state.files.find((item) => item.id === approval.path && item.projectId === approval.projectId)
        if (file) {
          const read = await apiReadWorkspaceFile(approval.projectId, approval.path)
          if (useAuthStore.getState().user !== owner) return
          set((current) => ({
            error: current.files.some(item => item.id === file.id && item.projectId === approval.projectId && item.unsaved)
              ? 'The approved edit changed the saved file. Your unsaved draft is still open.' : current.error,
            files: current.files.map((item) => item.id === file.id && item.projectId === approval.projectId && !item.unsaved
              ? {
                  ...item,
                  content: read.content,
                  originalContent: read.content,
                  contentHash: read.content_hash,
                  unsaved: false,
                }
              : item),
          }))
        }
      }
    } catch (error) {
      if (error instanceof ApiRequestError && [404, 409, 410].includes(error.status)) {
        set((state) => ({
          pendingAgentApprovals: state.pendingAgentApprovals.filter(
            (item) => item.approvalId !== approvalId,
          ),
        }))
      }
      reportError(set, error)
    } finally {
      set((state) => ({
        processingApprovalIds: state.processingApprovalIds.filter((id) => id !== approvalId),
      }))
    }
  },

  rejectAgentEdit: async (approvalId) => {
    if (get().processingApprovalIds.includes(approvalId)) return
    const approval = get().pendingAgentApprovals.find((item) => item.approvalId === approvalId)
    if (!approval) return
    set((state) => ({
      processingApprovalIds: [...state.processingApprovalIds, approvalId],
      error: null,
    }))
    try {
      if (approval.validation) {
        await decideAgentValidation(approval.projectId, approvalId, 'reject')
      } else {
        await apiRejectAgentEdit(approvalId)
      }
      set((state) => ({
        pendingAgentApprovals: state.pendingAgentApprovals.filter((item) => item.approvalId !== approvalId),
        agentActivity: [
          ...state.agentActivity,
          { id: crypto.randomUUID(), label: 'Approval rejected', time: new Date().toLocaleTimeString() },
        ].slice(-100),
      }))
    } catch (error) {
      if (error instanceof ApiRequestError && [404, 409, 410].includes(error.status)) {
        set((state) => ({
          pendingAgentApprovals: state.pendingAgentApprovals.filter(
            (item) => item.approvalId !== approvalId,
          ),
        }))
      }
      reportError(set, error)
    } finally {
      set((state) => ({
        processingApprovalIds: state.processingApprovalIds.filter((id) => id !== approvalId),
      }))
    }
  },

  submitTerminalLine: (command) => {
    const text = command.trim()
    if (!text) return
    set((state) => ({
      terminalLines: [
        ...state.terminalLines,
        line('input', text),
        line('note', 'Not executed. Terminal output will connect in a later phase.'),
      ],
    }))
  },
}))
