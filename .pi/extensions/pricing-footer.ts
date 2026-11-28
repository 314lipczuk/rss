/**
 * Pricing Footer Extension
 *
 * Replaces the built-in footer with one that shows pricing
 * next to the input/output token counts (matched to OpenRouter's $/M format).
 *
 * Toggle with: /pricing
 *
 * Example output:
 *   ↑1.2k($0.14/1M) ↓500($1.00/1M) R300 W50 CH15.2% $0.023 45.5%
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";

/** Format token counts compactly */
function formatTokens(count: number): string {
  if (count < 1000) return count.toString();
  if (count < 10000) return `${(count / 1000).toFixed(1)}k`;
  if (count < 1000000) return `${Math.round(count / 1000)}k`;
  if (count < 10000000) return `${(count / 1000000).toFixed(1)}M`;
  return `${Math.round(count / 1000000)}M`;
}

/** Format cost: cost is stored as $/M tokens → show $/1M (matching OpenRouter) */
function formatCostPerM(costPerMillion: number | undefined): string {
  if (costPerMillion === undefined || costPerMillion <= 0) return "";
  return `$${costPerMillion.toFixed(2)}/1M`;
}

/** Replace ~/home/path with ~/path */
function formatCwd(cwd: string, home: string | undefined): string {
  if (!home || cwd === home) return cwd === home ? "~" : cwd;
  if (cwd.startsWith(home)) return "~/" + cwd.slice(home.length + 1);
  return cwd;
}

/** Sanitize text for single-line footer display */
function sanitizeStatusText(text: string): string {
  return text.replace(/[\r\n\t]/g, " ").replace(/ +/g, " ").trim();
}

export default function (pi: ExtensionAPI) {
  let enabled = false;

  pi.registerCommand("pricing", {
    description: "Toggle pricing display in footer (e.g. $0.14/1M next to tokens)",
    handler: async (_args, ctx) => {
      enabled = !enabled;

      if (enabled) {
        ctx.ui.setFooter((tui, theme, footerData) => {
          const unsub = footerData.onBranchChange(() => tui.requestRender());

          return {
            dispose: unsub,
            invalidate() {},

            render(width: number): string[] {
              const branch = ctx.sessionManager.getBranch();
              const model = ctx.model;

              // Accumulate usage from session branch
              let totalInput = 0;
              let totalOutput = 0;
              let totalCacheRead = 0;
              let totalCacheWrite = 0;
              let totalCost = 0;
              let latestCacheHitRate: number | undefined;

              for (const entry of branch) {
                if (entry.type === "message" && entry.message.role === "assistant") {
                  const msg = entry.message as any;
                  totalInput += msg.usage.input;
                  totalOutput += msg.usage.output;
                  totalCacheRead += msg.usage.cacheRead;
                  totalCacheWrite += msg.usage.cacheWrite;
                  totalCost += msg.usage.cost.total;

                  const latestPromptTokens =
                    msg.usage.input + msg.usage.cacheRead + msg.usage.cacheWrite;
                  latestCacheHitRate =
                    latestPromptTokens > 0
                      ? (msg.usage.cacheRead / latestPromptTokens) * 100
                      : undefined;
                }
              }

              // Get context usage
              let contextPercent = "?";
              let contextWindow = 0;
              let contextPercentValue = 0;
              try {
                const ctxUsage = (ctx as any).getContextUsage?.();
                if (ctxUsage) {
                  contextWindow = ctxUsage.contextWindow ?? model?.contextWindow ?? 0;
                  contextPercent =
                    ctxUsage.percent !== null ? ctxUsage.percent.toFixed(1) : "?";
                  contextPercentValue = ctxUsage.percent ?? 0;
                }
              } catch {
                // fallback
              }

              // Get pricing from model (cost is $/M tokens)
              const modelAny = model as any;
              const costConfig = modelAny?.cost;
              const inputPrice = formatCostPerM(costConfig?.input);
              const outputPrice = formatCostPerM(costConfig?.output);
              const cacheReadPrice = formatCostPerM(costConfig?.cacheRead);

              // Build stats parts with pricing
              const statsParts: string[] = [];

              if (totalInput) {
                let part = `↑${formatTokens(totalInput)}`;
                if (inputPrice) part += `(${inputPrice})`;
                statsParts.push(part);
              }

              if (totalOutput) {
                let part = `↓${formatTokens(totalOutput)}`;
                if (outputPrice) part += `(${outputPrice})`;
                statsParts.push(part);
              }

              if (totalCacheRead) {
                let part = `R${formatTokens(totalCacheRead)}`;
                if (cacheReadPrice) part += `(${cacheReadPrice})`;
                statsParts.push(part);
              }

              if (totalCacheWrite) {
                statsParts.push(`W${formatTokens(totalCacheWrite)}`);
              }

              if ((totalCacheRead > 0 || totalCacheWrite > 0) && latestCacheHitRate !== undefined) {
                statsParts.push(`CH${latestCacheHitRate.toFixed(1)}%`);
              }

              // Cost string
              const isSub = modelAny?.provider
                ? ctx.sessionManager.modelRuntime?.isUsingOAuth(modelAny.provider)
                : false;
              statsParts.push(totalCost ? `$${totalCost.toFixed(3)}${isSub ? " (sub)" : ""}` : "$0.000");

              // Context percentage with color
              let contextColor = "dim";
              if (contextPercentValue > 90) contextColor = "error";
              else if (contextPercentValue > 70) contextColor = "warning";

              const contextStr = contextPercent === "?"
                ? `?/${formatTokens(contextWindow)}`
                : `${contextPercent}%/${formatTokens(contextWindow)}`;
              statsParts.push(theme.fg(contextColor, contextStr));

              let statsLeft = statsParts.join(" ");

              // Model on right side
              const modelName = model?.id || "no-model";
              const providerCount = footerData.getAvailableProviderCount?.() ?? 1;
              let rightSide = modelName;
              if (providerCount > 1 && model) {
                rightSide = `(${(model as any).provider}) ${modelName}`;
              }

              // Layout: left stats | padding | right model
              const leftWidth = visibleWidth(statsLeft);
              const rightWidth = visibleWidth(rightSide);

              let statsLine: string;
              if (leftWidth + 2 + rightWidth <= width) {
                statsLine = statsLeft + " ".repeat(width - leftWidth - rightWidth) + rightSide;
              } else if (leftWidth < width) {
                statsLine = truncateToWidth(statsLeft, width - 2 - rightWidth, "...") + "  " + rightSide;
              } else {
                statsLine = truncateToWidth(statsLeft, width, "...");
              }

              // pwd on first line
              let pwd = formatCwd(
                ctx.sessionManager.getCwd(),
                process.env.HOME
              );
              const branchName = footerData.getGitBranch?.();
              if (branchName) pwd = `${pwd} (${branchName})`;
              const sessName = ctx.sessionManager.getSessionName?.();
              if (sessName) pwd = `${pwd} • ${sessName}`;

              const lines = [
                truncateToWidth(theme.fg("dim", pwd), width),
                theme.fg("dim", statsLine),
              ];

              // Extension statuses
              const extStatuses = footerData.getExtensionStatuses?.();
              if (extStatuses?.size > 0) {
                const statusLine = Array.from(extStatuses.entries())
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([, text]) => sanitizeStatusText(text))
                  .join(" ");
                lines.push(truncateToWidth(theme.fg("dim", statusLine), width));
              }

              return lines;
            },
          };
        });
        ctx.ui.notify("Pricing footer enabled", "info");
      } else {
        ctx.ui.setFooter(undefined);
        ctx.ui.notify("Default footer restored", "info");
      }
    },
  });
}
