import type { DemoActivity } from '../types/index.ts'

export const DEMO_ACTIVITY: Record<string, DemoActivity> = {
  'proj-web': {
    task: 'Review the sample dashboard',
    summary: 'Example task for the devpilot-web project. No agent is running.',
    progress: 35,
    status: 'Idle',
    events: [
      { id: 'web-1', time: '09:12', label: 'Opened the sample project' },
      { id: 'web-2', time: '09:14', label: 'Read src/App.tsx' },
      { id: 'web-3', time: '09:16', label: 'Noted the placeholder button' },
    ],
    files: [
      { path: 'src/components/Button.tsx', change: 'Edited' },
      { path: 'src/index.css', change: 'Edited' },
    ],
  },
  'proj-api': {
    task: 'Review the sample tasks API',
    summary: 'Example task for the api-service project. No agent is running.',
    progress: 20,
    status: 'Idle',
    events: [
      { id: 'api-1', time: '16:02', label: 'Opened app/main.py' },
      { id: 'api-2', time: '16:04', label: 'Read the tasks route' },
      { id: 'api-3', time: '16:06', label: 'Checked the health response' },
    ],
    files: [
      { path: 'app/routes/tasks.py', change: 'Edited' },
      { path: 'app/main.py', change: 'Added' },
    ],
  },
}
