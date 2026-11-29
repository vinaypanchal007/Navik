import type { Project, TreeItem, WorkspaceFile } from '../types/index.ts'

export const PROJECTS: Project[] = [
  {
    id: 'proj-web',
    name: 'devpilot-web',
    description: 'Sample React application',
    workspacePath: null,
    createdAt: '',
    updatedAt: '',
  },
  {
    id: 'proj-api',
    name: 'api-service',
    description: 'Sample Python API',
    workspacePath: null,
    createdAt: '',
    updatedAt: '',
  },
]

export const FILE_TREES: Record<string, TreeItem[]> = {
  'proj-web': [
    {
      id: 'web-src',
      name: 'src',
      kind: 'folder',
      children: [
        { id: 'web-app', name: 'App.tsx', kind: 'file' },
        { id: 'web-main', name: 'main.tsx', kind: 'file' },
        {
          id: 'web-components',
          name: 'components',
          kind: 'folder',
          children: [{ id: 'web-button', name: 'Button.tsx', kind: 'file' }],
        },
        { id: 'web-css', name: 'index.css', kind: 'file' },
      ],
    },
    { id: 'web-package', name: 'package.json', kind: 'file' },
    { id: 'web-readme', name: 'README.md', kind: 'file' },
  ],
  'proj-api': [
    {
      id: 'api-app',
      name: 'app',
      kind: 'folder',
      children: [
        { id: 'api-main', name: 'main.py', kind: 'file' },
        {
          id: 'api-routes',
          name: 'routes',
          kind: 'folder',
          children: [{ id: 'api-tasks', name: 'tasks.py', kind: 'file' }],
        },
      ],
    },
    { id: 'api-requirements', name: 'requirements.txt', kind: 'file' },
    { id: 'api-readme', name: 'README.md', kind: 'file' },
  ],
}

export const INITIAL_EXPANDED = ['web-src', 'web-components', 'api-app', 'api-routes']

export const INITIAL_FILES: WorkspaceFile[] = [
  {
    id: 'web-app',
    name: 'App.tsx',
    path: 'src/App.tsx',
    language: 'typescript',
    content: `import { Button } from './components/Button'

const stats = [
  { label: 'Open tasks', value: '12' },
  { label: 'Reviews', value: '3' },
  { label: 'Deploys', value: '1' },
]

export default function App() {
  return (
    <main className="app">
      <h1>Sample dashboard</h1>
      <p>Placeholder screen for the Navik workspace.</p>
      <section className="stats">
        {stats.map((stat) => (
          <article key={stat.label}>
            <span>{stat.label}</span>
            <strong>{stat.value}</strong>
          </article>
        ))}
      </section>
      <Button>Refresh</Button>
    </main>
  )
}
`,
  },
  {
    id: 'web-main',
    name: 'main.tsx',
    path: 'src/main.tsx',
    language: 'typescript',
    content: `import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import './index.css'

const root = document.getElementById('root')

if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
}
`,
  },
  {
    id: 'web-button',
    name: 'Button.tsx',
    path: 'src/components/Button.tsx',
    language: 'typescript',
    content: `import type { ButtonHTMLAttributes } from 'react'

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement>

export function Button({ children, ...props }: ButtonProps) {
  return (
    <button className="button" type="button" {...props}>
      {children}
    </button>
  )
}
`,
  },
  {
    id: 'web-css',
    name: 'index.css',
    path: 'src/index.css',
    language: 'css',
    content: `:root {
  color-scheme: dark;
  font-family: Inter, sans-serif;
  background: #0c0c0e;
  color: #f3f3f4;
}

.app {
  max-width: 720px;
  margin: 0 auto;
  padding: 48px 20px;
}

.stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin: 24px 0;
}

.button {
  border: 1px solid #2a2a2e;
  background: #1c1c1f;
  color: inherit;
  border-radius: 8px;
  padding: 8px 12px;
}
`,
  },
  {
    id: 'web-package',
    name: 'package.json',
    path: 'package.json',
    language: 'json',
    content: `{
  "name": "devpilot-web",
  "private": true,
  "scripts": {
    "dev": "vite",
    "build": "vite build"
  },
  "dependencies": {
    "react": "^19.0.0",
    "react-dom": "^19.0.0"
  }
}
`,
  },
  {
    id: 'web-readme',
    name: 'README.md',
    path: 'README.md',
    language: 'markdown',
    content: `# devpilot-web

Sample React project opened in the Navik workspace.

The files in this editor are local preview data. They are not read from disk.
`,
  },
  {
    id: 'api-main',
    name: 'main.py',
    path: 'app/main.py',
    language: 'python',
    content: `from fastapi import FastAPI

from app.routes.tasks import router as tasks_router

app = FastAPI(title="Tasks API")
app.include_router(tasks_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
`,
  },
  {
    id: 'api-tasks',
    name: 'tasks.py',
    path: 'app/routes/tasks.py',
    language: 'python',
    content: `from fastapi import APIRouter

router = APIRouter(prefix="/tasks", tags=["tasks"])

TASKS = [
    {"id": 1, "title": "Sketch the dashboard", "done": False},
    {"id": 2, "title": "Write the health route", "done": True},
]


@router.get("")
def list_tasks() -> list[dict]:
    return TASKS
`,
  },
  {
    id: 'api-requirements',
    name: 'requirements.txt',
    path: 'requirements.txt',
    language: 'plaintext',
    content: `fastapi
uvicorn
`,
  },
  {
    id: 'api-readme',
    name: 'README.md',
    path: 'README.md',
    language: 'markdown',
    content: `# api-service

Sample Python API opened in the Navik workspace.

Routes and handlers here are preview text only.
`,
  },
]
