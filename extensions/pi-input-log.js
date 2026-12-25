import { appendFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

const FORMAT_VERSION = 1;
const MODES_THAT_TAKE_INPUT_WHILE_RUNNING = ["tui", "rpc"];

export default function (pi) {
	const folder = process.env.VARTARI_INPUT_LOG;
	if (!folder) return;
	pi.on("input", (event, ctx) => {
		if (!MODES_THAT_TAKE_INPUT_WHILE_RUNNING.includes(ctx.mode)) return;
		try {
			if (!ctx.sessionManager.getSessionFile()) return;
			const session = ctx.sessionManager.getSessionId();
			const line = JSON.stringify({
				version: FORMAT_VERSION,
				session,
				time: new Date().toISOString(),
				source: event.source,
				text: event.text,
			});
			mkdirSync(folder, { recursive: true, mode: 0o700 });
			appendFileSync(join(folder, `${session}.jsonl`), `${line}\n`, { mode: 0o600 });
		} catch (error) {
			ctx.ui.notify(`vartari input log not written: ${error.message}`, "warning");
		}
	});
}
