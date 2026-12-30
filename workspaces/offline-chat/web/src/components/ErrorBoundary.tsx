import React from "react";
import { t } from "../lib/lang";

/** A drawing error in one area must not empty the whole page: the others keep working. */
export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, { message: string }> {
  state = { message: "" };

  static getDerivedStateFromError(error: unknown) {
    return { message: error instanceof Error ? error.message : String(error) };
  }

  render() {
    if (!this.state.message) return this.props.children;
    return (
      <div className="p-6">
        <div className="notice error" role="alert">
          <b>{t("Questa parte non si può mostrare", "This part cannot be shown")}</b>
          <span className="code">{this.state.message}</span>
          <div>
            <button type="button" className="action quiet" onClick={() => this.setState({ message: "" })}>
              {t("Riprova", "Try again")}
            </button>
          </div>
        </div>
      </div>
    );
  }
}
