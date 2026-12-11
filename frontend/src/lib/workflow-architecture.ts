/** Both versions publish frozen content; old runs retain their original version. */
export function isSequentialWorkflow(version: unknown): boolean {
  return version === "workflow_sequential_agents_v1" || version === "workflow_sequential_agents_v2";
}
