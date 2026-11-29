import type { Conversation } from '../types/index.ts'

export const INITIAL_CONVERSATIONS: Conversation[] = [
  {
    id: 'chat-welcome',
    title: 'New chat',
    selectedModel: 'auto',
    createdAt: '2026-11-25T13:40:00.000Z',
    updatedAt: '2026-11-25T13:40:00.000Z',
    projectId: null,
    messages: [],
    messagesTotal: 0,
    messagesLoaded: 0,
  },
  {
    id: 'chat-dashboard',
    title: 'Build a React dashboard',
    selectedModel: 'auto',
    createdAt: '2026-11-25T09:24:00.000Z',
    updatedAt: '2026-11-25T09:24:00.000Z',
    projectId: 'proj-web',
    messages: [
      {
        id: 'msg-dashboard',
        role: 'user',
        content: 'Build a React dashboard with a sidebar, stat cards, and a dark theme.',
        createdAt: '2026-11-25T09:24:00.000Z',
        attachments: [],
      },
    ],
    messagesTotal: 1,
    messagesLoaded: 1,
  },
  {
    id: 'chat-routes',
    title: 'Review API routes',
    selectedModel: 'auto',
    createdAt: '2026-11-24T16:05:00.000Z',
    updatedAt: '2026-11-24T16:05:00.000Z',
    projectId: 'proj-api',
    messages: [
      {
        id: 'msg-routes',
        role: 'user',
        content: 'Review the tasks API and point out anything that should change before a client uses it.',
        createdAt: '2026-11-24T16:05:00.000Z',
        attachments: [],
      },
    ],
    messagesTotal: 1,
    messagesLoaded: 1,
  },
  {
    id: 'chat-store',
    title: 'Explain the store',
    selectedModel: 'auto',
    createdAt: '2026-11-23T11:18:00.000Z',
    updatedAt: '2026-11-23T11:18:00.000Z',
    projectId: 'proj-web',
    messages: [
      {
        id: 'msg-store',
        role: 'user',
        content: 'Explain how the sample screen is structured, starting with App.tsx.',
        createdAt: '2026-11-23T11:18:00.000Z',
        attachments: [],
      },
    ],
    messagesTotal: 1,
    messagesLoaded: 1,
  },
]
