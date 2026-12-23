// The judge's provider: Promptfoo's own OpenAI-compatible client, with a pause between calls.
//
// Groq's free tier gives qwen 1,000 output tokens a minute and counts a request by the output it
// may produce, not by what it does (run 49544262658: "Limit 1000, Requested 1018"). With
// max_tokens 400 two calls fit in a minute and three do not, and a case has up to six rubrics.
// Promptfoo's --delay only pauses between cases, so the pause between calls is here.
//
// `config` is the client's config, plus:
//   model          the Promptfoo provider id to call
//   minIntervalMs  the least time from the start of one call to the start of the next
import promptfoo from 'promptfoo'

// Promptfoo makes a new instance for every rubric, so the queue is shared by the whole process.
const pace = (globalThis[Symbol.for('portfolio-agent.judge-pace')] ??= {
  queue: Promise.resolve(),
  nextStart: 0,
})
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export default class PacedJudge {
  constructor({ config }) {
    const { model, minIntervalMs, ...client } = config
    this.model = model
    this.minIntervalMs = minIntervalMs
    this.client = client
    this.config = client
  }

  id() {
    return this.model
  }

  // Calls start one after the other, also when Promptfoo grades several rubrics at once.
  turn() {
    pace.queue = pace.queue.then(async () => {
      await sleep(Math.max(0, pace.nextStart - Date.now()))
      pace.nextStart = Date.now() + this.minIntervalMs
    })
    return pace.queue
  }

  async callApi(prompt, context, options) {
    this.provider ??= promptfoo.loadApiProvider(this.model, { options: { config: this.client } })
    const provider = await this.provider
    await this.turn()
    return provider.callApi(prompt, context, options)
  }
}
