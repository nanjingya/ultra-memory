#!/usr/bin/env node
/**
 * ultra-memory v5 MCP launcher (compatibility shim for npm / npx users).
 * Spawns the persistent pure-Python MCP server (ultra_memory.mcp_server)
 * once and pipes stdio directly, eliminating per-call subprocess overhead.
 */

const { spawn } = require("child_process");
const path = require("path");

const pkgRoot = path.resolve(__dirname, "..");
const pythonBin = process.env.ULTRA_MEMORY_PYTHON || "python3";
const args = ["-m", "ultra_memory", "mcp", ...process.argv.slice(2)];

const child = spawn(pythonBin, args, {
  stdio: "inherit",
  env: {
    ...process.env,
    PYTHONPATH: process.env.PYTHONPATH
      ? `${pkgRoot}${path.delimiter}${process.env.PYTHONPATH}`
      : pkgRoot,
  },
});

child.on("error", (err) => {
  console.error(`[ultra-memory] Failed to start Python MCP server: ${err.message}`);
  process.exit(1);
});

child.on("exit", (code) => {
  process.exit(code ?? 0);
});
