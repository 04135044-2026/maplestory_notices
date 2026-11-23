import { performance } from 'node:perf_hooks';
import { generateWith } from '../legacy/src/model-providers.mjs';
import { playerAssistant } from '../legacy/src/player-assist.mjs';

export function makeGenerate({ provider, settings, codex, geminiKey, fetchImpl = fetch }, trace) {
  return async (instruction, input, properties, media) => {
    async function attempt(selectedProvider) {
      const started = performance.now();
      const chosen = { ...settings, geminiKey: geminiKey ?? null };
      if (selectedProvider === 'codex' && !chosen.codexModel) chosen.codexModel = 'gpt-6.1-sol';
      const call = { provider: selectedProvider,
        model: selectedProvider === 'codex' ? chosen.codexModel : chosen.geminiModel || process.env.GEMINI_MODEL,
        started_at: new Date().toISOString(), http_statuses: [] };
      trace.model_calls.push(call);
      try {
        const generate = generateWith(selectedProvider, chosen, codex, async (...args) => {
          try {
            const response = await fetchImpl(...args);
            call.http_statuses.push(response.status);
            return response;
          } catch (error) {
            call.transport_error = { name: error.name, code: error.code };
            throw error;
          }
        });
        const output = await generate(instruction, input, properties, media);
        Object.assign(call, { success: true, model: output.metadata.model, usage: output.metadata.usage });
        return output;
      } catch (error) {
        call.success = false;
        call.error = { code: error.code, message: error.message, stack: error.stack };
        throw error;
      } finally { call.elapsed_ms = performance.now() - started; }
    }
    try { return await attempt(provider); }
    catch (error) {
      if (provider === 'gemini' && trace.model_calls.at(-1).http_statuses.includes(503)) return attempt('codex');
      throw error;
    }
  };
}

export function makeAsk(options, trace) {
  return playerAssistant(makeGenerate(options, trace));
}
