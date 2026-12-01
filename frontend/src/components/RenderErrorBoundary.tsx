import { Component, type ErrorInfo, type ReactNode } from 'react'

export type RenderErrorFallbackProps = {
  error: Error
  retry: () => void
}

type RenderErrorBoundaryProps = {
  children: ReactNode
  fallback?: (props: RenderErrorFallbackProps) => ReactNode
}

type RenderErrorBoundaryState = {
  error: Error | null
}

export class RenderErrorBoundary extends Component<RenderErrorBoundaryProps, RenderErrorBoundaryState> {
  state: RenderErrorBoundaryState = { error: null }

  static getDerivedStateFromError(error: Error): RenderErrorBoundaryState {
    return { error }
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // Keep render failures isolated without copying potentially private inputs into logs.
  }

  private retry = () => this.setState({ error: null })

  render() {
    if (this.state.error) {
      return this.props.fallback?.({ error: this.state.error, retry: this.retry }) ?? (
        <section className="page-render-error" role="alert">
          <h2>页面暂时无法显示</h2>
          <p>界面发生了意外错误。你可以重新打开当前页面，或返回世界库。</p>
          <button type="button" className="button button-secondary" onClick={this.retry}>重新打开页面</button>
        </section>
      )
    }
    return this.props.children
  }
}
