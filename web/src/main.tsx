import { Component, StrictMode } from "react";
import type { ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";

class WorkbenchBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return <main><section className="panel" role="alert">
      <h1>工作台未能显示</h1>
      <p>重新加载页面后，可以在历史报告中查看已保存的运行。</p>
      <button type="button" onClick={() => window.location.reload()}>重新加载</button>
    </section></main>;
  }
}

createRoot(document.getElementById("root")!).render(<StrictMode>
  <WorkbenchBoundary><App /></WorkbenchBoundary>
</StrictMode>);
