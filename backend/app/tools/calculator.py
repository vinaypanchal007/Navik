import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CalculatorArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["add", "subtract", "multiply", "divide"]
    left: float = Field(allow_inf_nan=False)
    right: float = Field(allow_inf_nan=False)


def calculate(operation: str, left: float, right: float) -> float:
    if not math.isfinite(left) or not math.isfinite(right):
        raise ValueError("Numbers must be finite.")
    if operation == "add":
        return left + right
    if operation == "subtract":
        return left - right
    if operation == "multiply":
        return left * right
    if operation == "divide":
        if right == 0:
            raise ZeroDivisionError("Cannot divide by zero.")
        return left / right
    raise ValueError("Unsupported calculator operation.")
