import { startMemoryOrchestratorServer } from "./app.mjs";

const service = await startMemoryOrchestratorServer();
if (!process.env.MEMORY_ORCHESTRATOR_API_TOKEN) {
  console.log(`打开记忆统筹：${service.url}/#access=${service.token}`);
}

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, async () => {
    await service.stop();
    process.exit(0);
  });
}
