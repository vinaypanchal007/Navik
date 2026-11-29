class AgentGuardrails:
    def __init__(
        self,
        *,
        max_iterations: int,
        max_tool_calls: int,
        timeout_seconds: float,
        tool_timeout_seconds: float,
        max_total_tokens: int,
    ) -> None:
        self.max_iterations = max_iterations
        self.max_tool_calls = max_tool_calls
        self.timeout_seconds = timeout_seconds
        self.tool_timeout_seconds = tool_timeout_seconds
        self.max_total_tokens = max_total_tokens
