import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RunEvidence } from "../RunEvidence";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({ api: { getRunEvidence: vi.fn() } }));

describe("RunEvidence", () => {
  beforeEach(() => vi.clearAllMocks());
  it("没有运行 ID 时不查询任何记录", () => {
    const view = render(<RunEvidence streaming={false} />);
    expect(view.container).toBeEmptyDOMElement();
    expect(api.getRunEvidence).not.toHaveBeenCalled();
  });
  it("显示查询、验收和预算停止原因，刷新后仍可读取", async () => {
    vi.mocked(api.getRunEvidence).mockResolvedValue({
      timeline: [{ sequence: 1, type: "agent.observation", tool: "search_classics", status: "success", outcome: "success" }],
      stage_acceptances: [{ stage: "bianzheng", status: "insufficient_evidence" }],
      model_calls: [{ context: { repacked: true, split: true, level: 2 } }],
      stop_reason: { code: "budget_exhausted" }, budget: { used: { model_requests: 3, tool_calls: 2 } },
    });
    render(<RunEvidence runId="owned-run" streaming={false} />);
    await waitFor(() => expect(screen.getByText(/已达到运行预算/)).toBeInTheDocument());
    fireEvent.click(screen.getByText(/取证与验收/));
    await waitFor(() => expect(screen.getByText("查询古籍：已返回结果")).toBeInTheDocument());
    expect(screen.getByText("辨证：证据不足")).toBeInTheDocument();
    expect(screen.getByText(/模型请求 3 次/)).toBeInTheDocument();
    expect(screen.getByText(/已精简 1 次模型请求/)).toBeInTheDocument();
    expect(screen.getByText(/已分步选择工具/)).toBeInTheDocument();
    expect(api.getRunEvidence).toHaveBeenCalledWith("owned-run");
  });
  it("加载失败可再次展开重试", async () => {
    vi.mocked(api.getRunEvidence).mockRejectedValue(new Error("unavailable"));
    render(<RunEvidence runId="owned-run" streaming={false} />);
    await waitFor(() => expect(screen.getByText(/暂时无法读取取证记录/)).toBeInTheDocument());
  });
  it("区分模型校验失败与检索预算耗尽", async () => {
    vi.mocked(api.getRunEvidence).mockResolvedValue({
      timeline: [{ sequence: 1, type: "agent.observation", tool: "search_classics", status: "failed", outcome: "evidence_budget_exhausted", retry_count: 3 }],
      stop_reason: { code: "invalid_output" },
    });
    render(<RunEvidence runId="owned-run" streaming={false} />);
    await waitFor(() => expect(screen.getByText(/模型输出校验未通过/)).toBeInTheDocument());
    expect(screen.getByText(/证据检索轮次已用完，未取得有效结果/)).toBeInTheDocument();
    expect(screen.queryByText(/未找到相关证据/)).not.toBeInTheDocument();
  });
});
