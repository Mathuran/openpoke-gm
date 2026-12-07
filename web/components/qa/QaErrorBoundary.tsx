'use client';

import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
  /** Changes when the feed is cleared: the boundary tries to render its children again. */
  resetKey: number;
}

interface State {
  failed: boolean;
}

// One malformed field in the QA data must not blank the page, the chat included.
export class QaErrorBoundary extends Component<Props, State> {
  override state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  override componentDidUpdate(previous: Props) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) this.setState({ failed: false });
  }

  override componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('QA panel failed to render', error, info.componentStack);
  }

  override render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="m-4 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">
        <p>The QA panel hit an error and was stopped. The chat is not affected.</p>
        <button
          type="button"
          className="mt-2 rounded-md border border-red-300 px-3 py-1 hover:bg-red-100"
          onClick={() => this.setState({ failed: false })}
        >
          Try again
        </button>
      </div>
    );
  }
}
