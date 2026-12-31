// Adapted from Hermes3D src/features/retro-office/systems/SceneErrorBoundary.tsx (MIT, © 2026 Luke The Dev).
// Around the WebGL canvas. Starting the renderer can fail for a moment (the browser briefly has no
// WebGL context left right after a reload), so the canvas is retried twice with a short wait; after
// that the DOM message says the office needs WebGL 2 and offers the Workbench.
import { Component, type ReactNode } from "react";

const MAX_AUTO_RETRIES = 2;
const RETRY_DELAY_MS = 1600;

interface Props {
  children: ReactNode;
  /** What to show once retries are used up; gets a function that tries once more. */
  fallback: (retry: () => void) => ReactNode;
  /** Shown while waiting to retry. */
  retrying: ReactNode;
}

interface State {
  failed: boolean;
  retries: number;
  mountKey: number;
}

export class SceneErrorBoundary extends Component<Props, State> {
  state: State = { failed: false, retries: 0, mountKey: 0 };
  private timer: number | null = null;

  static getDerivedStateFromError(): Partial<State> {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    console.warn("[office] the 3D renderer stopped", error);
    if (this.state.retries < MAX_AUTO_RETRIES) {
      this.timer = window.setTimeout(() => {
        this.setState((s) => ({ failed: false, retries: s.retries + 1, mountKey: s.mountKey + 1 }));
      }, RETRY_DELAY_MS);
    }
  }

  componentWillUnmount() {
    if (this.timer !== null) window.clearTimeout(this.timer);
  }

  private retry = () => this.setState((s) => ({ failed: false, retries: 0, mountKey: s.mountKey + 1 }));

  render() {
    if (this.state.failed) return this.state.retries < MAX_AUTO_RETRIES ? this.props.retrying : this.props.fallback(this.retry);
    // A fresh key gives three.js a new canvas element, which it needs after a failed start.
    return (
      <div key={this.state.mountKey} className="h-full w-full">
        {this.props.children}
      </div>
    );
  }
}
