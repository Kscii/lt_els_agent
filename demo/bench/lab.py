"""Opt-in detailed recordings for synthetic data only."""

from agent.host import Turn
from agent.server import app, main
from agent.settings import STATE, compact


class RecordedTurn(Turn):
    def record(self, event):
        self.trace.append(event)


class LabTurn(RecordedTurn):
    async def run(self):
        try:
            return await super().run()
        finally:
            path = STATE / "traces"
            path.mkdir(mode=0o700, exist_ok=True)
            with (path / (self.req.request_id + ".json")).open("x") as f:
                f.write(compact(dict(sources=self.sources, steps=self.trace)))


if __name__ == "__main__":
    app.state.turn_type = LabTurn
    main()
