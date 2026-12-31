from dataclasses import dataclass


@dataclass
class Budget:
    limit: float
    spent: float = 0

    def reserve(self, amount: float) -> bool:
        if self.spent + amount > self.limit:
            return False
        self.spent += amount
        return True

    def refund(self, amount: float) -> None:
        self.spent -= amount
