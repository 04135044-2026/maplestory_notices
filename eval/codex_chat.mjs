// Reuse the frozen baseline's ChatGPT-login CLI transport, without website code.
import { createCodexGenerator } from '../legacy/src/codex.mjs';
let input = '';
for await (const chunk of process.stdin) input += chunk;
try {
  const request = JSON.parse(input);
  const output = await createCodexGenerator()({
    instruction: request.instruction,
    parts: [{ text: request.input }],
    schema: request.schema,
    model: 'gpt-6.1-sol',
  });
  process.stdout.write(JSON.stringify(output));
} catch (error) {
  process.stdout.write(JSON.stringify({ error: {
    code: typeof error.code === 'string' ? error.code : 'MODEL_REQUEST_FAILED',
    status: Number.isInteger(error.status) ? error.status : 502,
  } }));
  process.exitCode = 1;
}
