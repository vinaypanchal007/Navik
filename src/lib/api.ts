import type {
  AppSettings,
  ChatMessage,
  CodeCitation,
  Conversation,
  ModelId,
  ModelOption,
  Project,
} from '../types/index.ts'

export interface ApiHealth {
  application_name: string
  status: string
  backend_status: string
}

export interface DependencyManagerOption {
  manager_id: string
  runtime_id: string
  label: string
  available: boolean
  reason: string | null
  online_fetch_supported: boolean
  offline_only: boolean
}

export interface DependencyManagerCatalog {
  enabled: boolean
  online_fetch_enabled: boolean
  managers: DependencyManagerOption[]
}

export interface DependencyApproval {
  id: string
  project_id: string
  manager_id: string
  runtime_id: string
  manager_label: string
  executable: string
  arguments: string[]
  manifest_paths: string[]
  status: 'pending' | 'applying' | 'approved' | 'rejected' | 'expired' | 'conflict' | 'failed'
  execution_id: string | null
  sandbox_id: string | null
  exit_code: number | null
  error_code: string | null
  created_at: string
  expires_at: string
  resolved_at: string | null
  cache_entry_id: string | null
  cache_bundle_sha256: string | null
  cache_bytes: number | null
  cache_hit: boolean
  packages: string[]
  package_count: number
  progress: string | null
}

export interface DependencyExecution {
  id: string
  status: string
  exit_code: number | null
  stdout: string
  stderr: string
  error_code: string | null
  sandbox_id: string | null
}

export interface DatabaseHealth {
  backend_status: string
  database_status: 'connected' | 'disconnected'
}

interface ApiConversation {
  id: string
  title: string
  project_id: string | null
  selected_model: ModelId
  created_at: string
  updated_at: string
}

interface ApiMessage {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  attachments: string[]
  citations?: CodeCitation[]
  request_id?: string | null
  created_at: string
}

interface ApiModel {
  id: string
  context_window: number | null
  max_completion_tokens: number | null
}

interface ApiModels {
  models: ApiModel[]
  default_model: string
}

interface ApiProject {
  id: string
  name: string
  description: string
  workspace_path: string | null
  created_at: string
  updated_at: string
}

interface Page<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

export interface MessagePage {
  items: ChatMessage[]
  total: number
  offset: number
  limit: number
}

export type ChatStreamEvent =
  | { event: 'response_started'; data: { request_id: string; user_message: ApiMessage; assistant_message_id: string; model: string } }
  | { event: 'content_delta'; data: { request_id: string; content: string } }
  | { event: 'response_completed'; data: { request_id: string; assistant_message: ApiMessage; model: string } }
  | { event: 'error'; data: { request_id: string; message: string; code?: string } }

export type AgentStreamEvent = {
  event:
    | 'agent_started'
    | 'plan_updated'
    | 'iteration_started'
    | 'tool_call_started'
    | 'tool_call_completed'
    | 'tool_call_failed'
    | 'response_delta'
    | 'agent_completed'
    | 'agent_cancelled'
    | 'agent_limit_reached'
    | 'token_usage_updated'
    | 'heartbeat'
    | 'workspace_loaded'
    | 'directory_created'
    | 'file_read'
    | 'file_created'
    | 'file_edit_proposed'
    | 'approval_required'
    | 'validation_started'
    | 'validation_finished'
    | 'correction_attempt'
    | 'approval_granted'
    | 'approval_rejected'
    | 'approval_expired'
    | 'file_modified'
    | 'file_operation_failed'
    | 'agent_error'
  data: {
    run_id: string
    sequence?: number
    timestamp: string
    data: Record<string, unknown>
  }
}

const REQUEST_TIMEOUT_MS = 8_000
let csrfInitialization: Promise<void> | null = null

function csrfToken(): string {
  const match = document.cookie
    .split('; ')
    .find((item) => item.startsWith('devpilot_csrf='))
  return match ? decodeURIComponent(match.slice(match.indexOf('=') + 1)) : ''
}

let refreshPromise: Promise<boolean> | null = null

async function refreshSession(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = fetch('/api/auth/refresh', {
      method: 'POST',
      credentials: 'include',
      headers: { 'X-CSRF-Token': csrfToken(), Accept: 'application/json' },
    }).then((response) => response.ok).finally(() => {
      refreshPromise = null
    })
  }
  return refreshPromise
}

export interface AuthUser {
  id: string
  full_name: string
  email: string
  is_active: boolean
  created_at: string
  updated_at: string
  last_login_at: string | null
}

export class ApiRequestError extends Error {
  readonly status: number

  constructor(
    message: string,
    status: number,
  ) {
    super(message)
    this.name = 'ApiRequestError'
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit, retryMessage?: string, responseType: 'json' | 'blob' = 'json'): Promise<T> {
  const controller = new AbortController()
  const timeoutMs = path.endsWith('/terminal/execute')
    ? 60_000
    : path.includes('/dependencies/approvals/') && path.endsWith('/approve')
      ? 180_000
      : REQUEST_TIMEOUT_MS
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs)

  try {
    const method = (init?.method || 'GET').toUpperCase()
    const doFetch = () => fetch(path, {
      ...init,
      credentials: 'include',
      signal: controller.signal,
      headers: {
        Accept: 'application/json',
        ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
        ...(method !== 'GET' && method !== 'HEAD' ? { 'X-CSRF-Token': csrfToken() } : {}),
        ...init?.headers,
      },
    })
    let response = await doFetch()
    if (response.status === 401 && csrfToken() && !path.startsWith('/api/auth/login') && !path.startsWith('/api/auth/register')) {
      if (await refreshSession()) {
        if (retryMessage) {
          throw new ApiRequestError(retryMessage, 401)
        }
        response = await doFetch()
      }
    }
    if (response.ok && responseType === 'blob') return await response.blob() as T
    const data: unknown = response.status === 204 ? undefined : await response.json()

    if (!response.ok) {
      const detail =
        typeof data === 'object' && data !== null && 'detail' in data
          ? data.detail
          : `API request failed with HTTP ${response.status}.`
      const message = typeof detail === 'string' ? detail : `API request failed with HTTP ${response.status}.`
      throw new ApiRequestError(message, response.status)
    }

    return data as T
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new Error('The backend request timed out. Check that FastAPI and MongoDB are running.')
    }
    if (error instanceof TypeError) {
      throw new Error('Cannot reach the backend. Check that FastAPI is running.')
    }
    throw error
  } finally {
    window.clearTimeout(timeoutId)
  }
}

export function exportProjectZip(projectId: string) {
  return request<Blob>(`/api/projects/${encodeURIComponent(projectId)}/workspace/export`,
    { headers: { Accept: 'application/zip' } }, undefined, 'blob')
}

export interface ProjectMemoryEntry {
  id: string
  text: string
  created_at: string
  updated_at: string
}

function projectMemoryPath(projectId: string, entryId?: string) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/memory`
  return entryId ? `${base}/${encodeURIComponent(entryId)}` : base
}

export function listProjectMemory(projectId: string) {
  return request<ProjectMemoryEntry[]>(projectMemoryPath(projectId))
}

export function saveProjectMemory(projectId: string, text: string, entryId?: string) {
  return request<ProjectMemoryEntry>(projectMemoryPath(projectId, entryId), {
    method: entryId ? 'PATCH' : 'POST',
    body: JSON.stringify({ text }),
  })
}

export function deleteProjectMemory(projectId: string, entryId: string) {
  return request<void>(projectMemoryPath(projectId, entryId), { method: 'DELETE' })
}

export interface ProjectPreview {
  status: 'stopped' | 'starting' | 'ready' | 'stopping' | 'failed'
  url: string | null
  error: string | null
}

export function projectPreview(projectId: string, action?: 'stop' | { arguments: string[]; port: number }) {
  const path = `/api/projects/${encodeURIComponent(projectId)}/preview`
  if (action === 'stop') return request<ProjectPreview>(path, { method: 'DELETE' })
  if (action) return request<ProjectPreview>(path, { method: 'POST', body: JSON.stringify(action) })
  return request<ProjectPreview>(path)
}

function mapMessage(message: ApiMessage): ChatMessage {
  return {
    id: message.id,
    role: message.role,
    content: message.content,
    attachments: message.attachments ?? [],
    citations: message.citations ?? [],
    createdAt: message.created_at,
    requestId: message.request_id ?? undefined,
    status: 'complete',
  }
}

function mapConversation(
  conversation: ApiConversation,
  messages: ChatMessage[] = [],
  messagesTotal = messages.length,
): Conversation {
  return {
    id: conversation.id,
    title: conversation.title,
    projectId: conversation.project_id,
    selectedModel: conversation.selected_model,
    createdAt: conversation.created_at,
    updatedAt: conversation.updated_at,
    messages,
    messagesTotal,
    messagesLoaded: messages.length,
  }
}

function mapProject(project: ApiProject): Project {
  return {
    id: project.id,
    name: project.name,
    description: project.description,
    workspacePath: project.workspace_path,
    createdAt: project.created_at,
    updatedAt: project.updated_at,
  }
}

export async function fetchHealth(): Promise<ApiHealth> {
  return request<ApiHealth>('/api/health')
}

export async function fetchDatabaseHealth(): Promise<DatabaseHealth> {
  return request<DatabaseHealth>('/api/health/database')
}

export async function initializeCsrf(): Promise<void> {
  if (!csrfInitialization) {
    csrfInitialization = fetch('/api/auth/csrf', { credentials: 'include' })
      .then(async (response) => {
        if (!response.ok) throw new ApiRequestError('CSRF token initialization failed.', response.status)
      })
      .finally(() => {
        csrfInitialization = null
      })
  }
  await csrfInitialization
}

export async function register(values: {
  fullName: string
  email: string
  password: string
  confirmPassword: string
}): Promise<AuthUser> {
  if (!csrfToken()) await initializeCsrf()
  return request<AuthUser>('/api/auth/register', {
    method: 'POST',
    body: JSON.stringify({
      full_name: values.fullName,
      email: values.email,
      password: values.password,
      confirm_password: values.confirmPassword,
    }),
  })
}

export async function login(values: { email: string; password: string }): Promise<AuthUser> {
  if (!csrfToken()) await initializeCsrf()
  return request<AuthUser>('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify(values),
  })
}

export async function fetchCurrentUser(): Promise<AuthUser> {
  return request<AuthUser>('/api/auth/me')
}

export async function logout(): Promise<void> {
  await request<void>('/api/auth/logout', { method: 'POST' })
}

export async function listConversations(): Promise<Conversation[]> {
  const page = await request<Page<ApiConversation>>('/api/conversations?limit=100&offset=0')
  return page.items.map((conversation) => mapConversation(conversation))
}

export async function getConversation(id: string): Promise<Conversation> {
  const [conversation, page] = await Promise.all([
    request<ApiConversation>(`/api/conversations/${encodeURIComponent(id)}`),
    request<Page<ApiMessage>>(`/api/conversations/${encodeURIComponent(id)}/messages?limit=100&offset=0&latest=true`),
  ])
  return mapConversation(conversation, page.items.map(mapMessage), page.total)
}

export async function listOlderMessages(id: string, offset: number): Promise<MessagePage> {
  const page = await request<Page<ApiMessage>>(
    `/api/conversations/${encodeURIComponent(id)}/messages?limit=100&offset=${offset}&latest=true`,
  )
  return {
    items: page.items.map(mapMessage),
    total: page.total,
    offset: page.offset,
    limit: page.limit,
  }
}

export async function createConversation(values: {
  title?: string
  projectId?: string | null
  selectedModel: ModelId
}): Promise<Conversation> {
  const conversation = await request<ApiConversation>('/api/conversations', {
    method: 'POST',
    body: JSON.stringify({
      title: values.title ?? 'New chat',
      project_id: values.projectId ?? null,
      selected_model: values.selectedModel,
    }),
  })
  return mapConversation(conversation)
}

export async function patchConversation(
  id: string,
  values: { title?: string; projectId?: string | null; selectedModel?: ModelId },
): Promise<Conversation> {
  const conversation = await request<ApiConversation>(`/api/conversations/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: JSON.stringify({
      ...(values.title !== undefined ? { title: values.title } : {}),
      ...(values.projectId !== undefined ? { project_id: values.projectId } : {}),
      ...(values.selectedModel !== undefined ? { selected_model: values.selectedModel } : {}),
    }),
  })
  return mapConversation(conversation)
}

export async function deleteConversation(id: string): Promise<void> {
  await request<void>(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function createMessage(
  conversationId: string,
  values: { content: string; attachments: string[] },
  requestId: string,
): Promise<ChatMessage> {
  const message = await request<ApiMessage>(
    `/api/conversations/${encodeURIComponent(conversationId)}/messages`,
    {
      method: 'POST',
      body: JSON.stringify(values),
      headers: { 'Idempotency-Key': requestId },
    },
  )
  return mapMessage(message)
}

export async function listModels(): Promise<{ models: ModelOption[]; defaultModel: ModelId }> {
  const response = await request<ApiModels>('/api/models')
  return {
    models: response.models.map((model) => ({
      id: model.id,
      label: model.id,
      detail: model.context_window ? `${model.context_window.toLocaleString()} token context` : 'Groq chat model',
      contextWindow: model.context_window,
      maxCompletionTokens: model.max_completion_tokens,
    })),
    defaultModel: response.default_model,
  }
}

export function requestInlineCompletion(values: { language: string; before: string; after: string; selected_model: string }, signal: AbortSignal) {
  return request<{ completion: string }>('/api/chat/inline-completion', { method: 'POST', body: JSON.stringify(values), signal })
}

export async function streamChat(
  values: {
    conversationId: string
    message: string
    selectedModel: ModelId
    requestId: string
    attachments: string[]
  },
  signal: AbortSignal,
  onEvent: (event: ChatStreamEvent) => void,
): Promise<void> {
  let response: Response
  try {
    const chatFetch = () => fetch('/api/chat/stream', {
      method: 'POST',
      signal,
      credentials: 'include',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken(),
      },
      body: JSON.stringify({
        conversation_id: values.conversationId,
        message: values.message,
        selected_model: values.selectedModel,
        request_id: values.requestId,
        attachments: values.attachments,
      }),
    })
    response = await chatFetch()
    if (response.status === 401 && await refreshSession()) {
      response = await chatFetch()
    }
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new Error('Cannot reach the AI backend. Check that FastAPI is running.')
  }

  if (!response.ok) {
    const data: unknown = await response.json().catch(() => undefined)
    const detail =
      typeof data === 'object' && data !== null && 'detail' in data ? data.detail : null
    throw new Error(
      typeof detail === 'string' ? detail : `Chat request failed with HTTP ${response.status}.`,
    )
  }
  if (!response.body) throw new Error('The backend did not start a streaming response.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      let boundary = buffer.indexOf('\n\n')
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        const parsed = parseSseBlock(block)
        if (parsed) onEvent(parsed)
        boundary = buffer.indexOf('\n\n')
      }
      if (done) break
    }
    const finalEvent = parseSseBlock(buffer)
    if (finalEvent) onEvent(finalEvent)
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    if (error instanceof Error && error.message === 'The backend returned an invalid streaming event.') {
      throw error
    }
    throw new Error('The response stream was interrupted. Retry this request.')
  }
}

function parseSseBlock(block: string): ChatStreamEvent | null {
  let event = ''
  const data: string[] = []
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    if (line.startsWith('data:')) data.push(line.slice(5).trim())
  }
  if (!event || data.length === 0) return null
  try {
    return { event, data: JSON.parse(data.join('\n')) } as ChatStreamEvent
  } catch {
    throw new Error('The backend returned an invalid streaming event.')
  }
}

export async function streamAgent(
  values: {
    conversationId: string
    projectId?: string
    activeFile?: string
    message: string
    selectedModel: ModelId
    requestId: string
    attachments: string[]
  },
  signal: AbortSignal,
  onEvent: (event: AgentStreamEvent) => void,
): Promise<void> {
  const agentFetch = () => fetch('/api/agent/stream', {
    method: 'POST',
    signal,
    credentials: 'include',
    headers: {
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken(),
    },
    body: JSON.stringify({
      conversation_id: values.conversationId,
      project_id: values.projectId,
      active_file: values.activeFile,
      message: values.message,
      selected_model: values.selectedModel,
      request_id: values.requestId,
      attachments: values.attachments,
    }),
  })
  let response = await agentFetch()
  if (response.status === 401 && await refreshSession()) {
    response = await agentFetch()
  }
  if (!response.ok) {
    const data: unknown = await response.json().catch(() => undefined)
    const detail =
      typeof data === 'object' && data !== null && 'detail' in data ? data.detail : null
    throw new Error(typeof detail === 'string' ? detail : `Agent request failed with HTTP ${response.status}.`)
  }
  if (!response.body) throw new Error('The backend did not start an agent stream.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { value, done } = await reader.read()
    buffer += decoder.decode(value, { stream: !done })
    let boundary = buffer.indexOf('\n\n')
    while (boundary >= 0) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      let event = ''
      let jsonData = ''
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        if (line.startsWith('data:')) jsonData = line.slice(5).trim()
      }
      if (event && jsonData) onEvent({ event, data: JSON.parse(jsonData) } as AgentStreamEvent)
      boundary = buffer.indexOf('\n\n')
    }
    if (done) break
  }
}

export async function cancelAgent(runId: string): Promise<void> {
  await request<void>(`/api/agent/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' })
}

export async function approveAgentEdit(approvalId: string) {
  return request<{ file?: { content_hash: string }; deleted?: { path: string; directory: boolean } }>(
    `/api/projects/approvals/${encodeURIComponent(approvalId)}/approve`, { method: 'POST' },
  )
}

export async function rejectAgentEdit(approvalId: string): Promise<unknown> {
  return request(`/api/projects/approvals/${encodeURIComponent(approvalId)}/reject`, { method: 'POST' })
}

export function decideAgentValidation(projectId: string, approvalId: string, decision: 'approve' | 'reject') {
  return request(
    `/api/agent/projects/${encodeURIComponent(projectId)}/validation-approvals/${encodeURIComponent(approvalId)}/${decision}`,
    { method: 'POST' },
  )
}

export interface WorkspaceTreeItem {
  name: string
  path: string
  type: 'file' | 'directory'
  size?: number
  children?: WorkspaceTreeItem[]
}

export async function getWorkspaceTree(projectId: string, path = '', depth = 8): Promise<WorkspaceTreeItem[]> {
  const response = await request<{ items: WorkspaceTreeItem[] }>(
    `/api/projects/${encodeURIComponent(projectId)}/files/tree?path=${encodeURIComponent(path)}&depth=${depth}`,
  )
  return response.items
}

export async function readWorkspaceFile(projectId: string, path: string, forEditor = false): Promise<{
  path: string
  content: string
  size: number
  line_count: number
  content_hash: string
  truncated: boolean
}> {
  return request(`/api/projects/${encodeURIComponent(projectId)}/files/content`, {
    method: 'POST',
    body: JSON.stringify(forEditor ? { path, for_editor: true } : { path }),
  })
}

export async function saveWorkspaceFile(
  projectId: string,
  path: string,
  content: string,
  expectedHash: string,
): Promise<{ path: string; name: string; size: number; content_hash: string }> {
  return request(`/api/projects/${encodeURIComponent(projectId)}/files/content`, {
    method: 'PUT',
    body: JSON.stringify({ path, content, expected_hash: expectedHash }),
  })
}

export async function createWorkspaceFile(projectId: string, path: string, content: string): Promise<WorkspaceFileMetadata> {
  return request(`/api/projects/${encodeURIComponent(projectId)}/files/create`, {
    method: 'POST',
    body: JSON.stringify({ path, content }),
  })
}

export function createWorkspaceDirectory(projectId: string, path: string): Promise<{ path: string; created: boolean }> {
  return request(`/api/projects/${encodeURIComponent(projectId)}/directories`, {
    method: 'POST',
    body: JSON.stringify({ path }),
  })
}

export function deleteWorkspaceEntry(projectId: string, path: string, kind: 'file' | 'folder'): Promise<void> {
  const query = new URLSearchParams({ path, directory: String(kind === 'folder') })
  return request(`/api/projects/${encodeURIComponent(projectId)}/files/content?${query}`, {
    method: 'DELETE',
  })
}

export interface WorkspaceFileMetadata {
  path: string
  name: string
  extension: string
  size: number
  last_modified: string
  content_hash: string | null
  file_type: string
}

export async function listProjects(): Promise<Project[]> {
  const projects = await request<ApiProject[]>('/api/projects')
  return projects.map(mapProject)
}

export async function createProject(values: {
  name: string
  description: string
  workspacePath?: string | null
}): Promise<Project> {
  const project = await request<ApiProject>('/api/projects', {
    method: 'POST',
    body: JSON.stringify({
      name: values.name,
      description: values.description,
      workspace_path: values.workspacePath ?? null,
    }),
  }, 'Your session was renewed. Select Create project again.')
  return mapProject(project)
}

export async function patchProject(
  id: string,
  values: { name?: string; description?: string; workspacePath?: string | null },
): Promise<Project> {
  const project = await request<ApiProject>(`/api/projects/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: JSON.stringify({
      ...(values.name !== undefined ? { name: values.name } : {}),
      ...(values.description !== undefined ? { description: values.description } : {}),
      ...(values.workspacePath !== undefined ? { workspace_path: values.workspacePath } : {}),
    }),
  })
  return mapProject(project)
}

export async function deleteProject(id: string): Promise<void> {
  await request<void>(`/api/projects/${encodeURIComponent(id)}`, { method: 'DELETE' }, 'Your session was renewed. Select Delete project again.')
}

export async function getSettings(): Promise<AppSettings> {
  return request<AppSettings>('/api/settings')
}

export async function patchSettings(values: {
  theme?: AppSettings['theme']
  selected_model?: ModelId
  preferences?: Partial<AppSettings['preferences']>
}): Promise<AppSettings> {
  return request<AppSettings>('/api/settings', {
    method: 'PATCH',
    body: JSON.stringify(values),
  })
}

export function executeTerminal(
  projectId: string,
  runtime: 'python' | 'nodejs',
  executable: string,
  args: string[],
  sandboxId?: string,
) {
  return request<{
    status: string
    exit_code: number | null
    output: string
    output_truncated: boolean
    sandbox_id: string | null
  }>(
    `/api/projects/${encodeURIComponent(projectId)}/terminal/execute`,
    {method: 'POST', body: JSON.stringify({runtime, executable, args, ...(sandboxId ? {sandbox_id: sandboxId} : {})})},
  )
}

export function listDependencyManagers(projectId: string): Promise<DependencyManagerCatalog> {
  return request<DependencyManagerCatalog>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/managers`,
  )
}

export interface TerminalExecution {
  id: string
  runtime_id: string
  executable: string
  arguments: string[]
  working_directory: string
  interactive?: boolean
  status: string
  stdout: string
  stderr: string
  sandbox_id: string | null
  exit_code: number | null
  duration_ms: number | null
  timed_out: boolean
  cancelled: boolean
  output_truncated: boolean
  error_code: string | null
}

export function terminalExecutions(projectId: string) {
  return request<TerminalExecution[]>(`/api/projects/${encodeURIComponent(projectId)}/terminal/executions?limit=10`)
}

export function diagnoseTerminalExecution(projectId: string, executionId: string, modelId: string, signal: AbortSignal) {
  const path = `/api/projects/${encodeURIComponent(projectId)}/terminal/executions/${encodeURIComponent(executionId)}/diagnosis`
  return request<{ diagnosis: string }>(`${path}?model_id=${encodeURIComponent(modelId)}`, { method: 'POST', signal })
}

export interface TerminalProfile {
  id: string
  runtime_id: string
  label: string
  extensions: string[]
  markers: string[]
  example: string
  image: string
  executables: string[]
  available: boolean
  reason: string | null
}

export function listTerminalProfiles() {
  return request<{ profiles: TerminalProfile[] }>('/api/sandboxes/runtimes')
}

export function runTerminalFile(
  projectId: string,
  profileId: string,
  path: string,
  sandboxId?: string,
  interactive = true,
) {
  return request<TerminalExecution>(`/api/projects/${encodeURIComponent(projectId)}/terminal/files/run`, {
    method: 'POST',
    body: JSON.stringify({
      client_request_id: crypto.randomUUID(), profile_id: profileId, path, sandbox_id: sandboxId, interactive,
    }),
  })
}

export function releaseTerminalDependencySandbox(projectId: string, sandboxId: string) {
  return request<void>(`/api/projects/${encodeURIComponent(projectId)}/terminal/dependency-sandboxes/${encodeURIComponent(sandboxId)}`, {
    method: 'DELETE',
  })
}

export function startTerminalExecution(
  projectId: string,
  runtime: string,
  executable: string,
  args: string[],
  sandboxId?: string,
  interactive = false,
) {
  return request<TerminalExecution>(`/api/projects/${encodeURIComponent(projectId)}/terminal/executions`, {
    method: 'POST',
    body: JSON.stringify({
      client_request_id: crypto.randomUUID(), runtime_id: runtime, executable,
      arguments: args, ...(sandboxId ? { sandbox_id: sandboxId } : {}), interactive,
    }),
  })
}

export function terminalExecution(projectId: string, id: string, cancel = false) {
  const path = `/api/projects/${encodeURIComponent(projectId)}/terminal/executions/${encodeURIComponent(id)}`
  return request<TerminalExecution>(cancel ? path + '/cancel' : path, cancel ? { method: 'POST' } : undefined)
}

export function sendTerminalInput(projectId: string, id: string, line: string) {
  const path = `/api/projects/${encodeURIComponent(projectId)}/terminal/executions/${encodeURIComponent(id)}/input`
  return request<void>(path, { method: 'POST', body: JSON.stringify({ line }) })
}

export interface DebugApproval {
  id: string
  script: string
  timeout: number
  expires_at: string
}

export interface DebugSession {
  id: string
  status: string
  error: string | null
  exit_code: number | null
  next_offset: number
  output_base64: string
}

function debugPath(projectId: string) {
  return `/api/projects/${encodeURIComponent(projectId)}/debug`
}

export function proposeDebug(projectId: string, script: string) {
  return request<DebugApproval>(debugPath(projectId) + '/approvals', { method: 'POST', body: JSON.stringify({ script }) })
}

export function decideDebug(projectId: string, id: string, decision: 'approve' | 'reject') {
  return request<DebugSession>(`${debugPath(projectId)}/approvals/${encodeURIComponent(id)}/${decision}`, { method: 'POST' })
}

export function currentDebug(projectId: string) {
  return request<{ id: string | null }>(debugPath(projectId) + '/session')
}

export function readDebug(projectId: string, id: string, offset: number) {
  return request<DebugSession>(`${debugPath(projectId)}/sessions/${encodeURIComponent(id)}?offset=${offset}&wait=1`)
}

export function sendDebug(projectId: string, id: string, text: string) {
  return request<void>(`${debugPath(projectId)}/sessions/${encodeURIComponent(id)}/input`, {
    method: 'POST', body: JSON.stringify({ text }),
  })
}

export function stopDebug(projectId: string, id: string) {
  return request<DebugSession>(`${debugPath(projectId)}/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export function createDependencyApproval(
  projectId: string,
  managerId: string,
): Promise<DependencyApproval> {
  return request<DependencyApproval>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/approvals`,
    {method: 'POST', body: JSON.stringify({manager_id: managerId})},
  )
}

export function listDependencyApprovals(projectId: string): Promise<DependencyApproval[]> {
  return request<DependencyApproval[]>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/approvals`,
  )
}

export function approveDependencyInstallation(
  projectId: string,
  approvalId: string,
): Promise<{approval: DependencyApproval; execution: DependencyExecution}> {
  return request<{approval: DependencyApproval; execution: DependencyExecution}>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/approvals/${encodeURIComponent(approvalId)}/approve`,
    {method: 'POST'},
  )
}

export function getDependencyApproval(
  projectId: string,
  approvalId: string,
): Promise<DependencyApproval> {
  return request<DependencyApproval>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/approvals/${encodeURIComponent(approvalId)}`,
  )
}

export function rejectDependencyInstallation(
  projectId: string,
  approvalId: string,
): Promise<{approval: DependencyApproval}> {
  return request<{approval: DependencyApproval}>(
    `/api/projects/${encodeURIComponent(projectId)}/dependencies/approvals/${encodeURIComponent(approvalId)}/reject`,
    {method: 'POST'},
  )
}
