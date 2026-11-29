import { Component, type ReactNode } from 'react'

interface Props {
  children: ReactNode
}

interface State {
  message: string | null
}

export class PanelBoundary extends Component<Props, State> {
  state: State = { message: null }

  static getDerivedStateFromError(error: Error): State {
    return { message: error.message }
  }

  render() {
    if (this.state.message) {
      return (
        <div className="flex h-full items-center justify-center px-6 text-center text-sm text-muted">
          The editor could not be loaded. {this.state.message}
        </div>
      )
    }
    return this.props.children
  }
}
