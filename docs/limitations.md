[Documentation](README.md)

# Known limitations

## Replay

- **Unsupported calls.** Trazo refuses to replay these rather than run them for
  real: text-completion (non-chat) LangChain models, LangChain event streaming,
  CrewAI tools found at run time (MCP servers), and CrewAI's own memory
  (`memory=True`).
- **Failed calls keep only their type and message.** Other details on the
  exception, such as a response object, are lost. An exception type that is not
  loaded at replay is raised as a stand-in of the same name. CrewAI model
  failures all replay as `Exception`.
- **Some values have no JSON form.** `NaN`, infinity and arbitrary Python objects
  are recorded as a `$unrepresentable` marker holding their text, and replay
  returns that marker instead of the original value.
- **Failed memory calls are not recorded.** Neither are failed calls in runs
  recorded with 0.3.0 or earlier. Replaying past one reports a divergence.

## Forking

- **A fork assumes a tool gives the same answer to the same question.** If a tool
  that ran for real changed something, a later recorded lookup of it is out of
  date.
- **In-process memory is incomplete after a real write.** Once a fork really
  writes to memory, later reads are real too. A store kept in the process lacks
  what the recorded part of the run had written.

## Detection

- **Expect lower accuracy than the regression corpus shows.** The detectors score
  100% on it, but it holds only two distinct behaviors per fault, and the
  detectors were tuned on it. On
  [288 held-out runs](../benchmark/README.md#real-models-held-out) with real
  models, 96 of 157 stuck runs were flagged, and 4 of 130 healthy ones.
- **An error that looks new each time hides a stall.** `stall` takes a new word in a
  result as news, and a request id, trace id or timestamp is one. It flagged none of
  48 such runs, and `loop` caught 13. A rejection worded differently each time has
  the same effect.
- **`stall` needs three fruitless rounds.** A run that ends sooner is not flagged. It
  has been tested on LangGraph only.
- **`loop` can flag an ordinary chat.** If one run covers several questions about the
  same thing, the agent may open one record four times. `loop` flagged 4 of 48 such
  chats, two of them for this reason. With policies enforced, its external tool calls are then blocked. Raise
  `TRAZO_DETECT_LOOP_MIN_REPEATS` for long chats.
- **A reply that repeats itself is not seen.** Detectors compare calls. They do not
  look inside one long model reply.
- **`thrash` has not yet caught anything alone.** On real models it fired on 5 of
  768 runs, and `loop` flagged all of them too.
  `thrash` flags only varied calls that keep returning the identical result, so
  it misses a tool that fails differently each time.
- **Goal-drift detection is unproven.** It needs a judge model, and the one tried
  (Qwen2.5 3B) flagged every run. While it waits for the judge, other detectors
  on the same worker wait too.

## Policy enforcement

- **A detection takes a moment to reach policy.** Events are sent in batches every
  half second and scored in the background, so an agent can make another call or
  two after the one that completed a loop. An agent that makes many calls a second
  can finish before the loop is flagged.
- **CrewAI crews continue after a denial.** CrewAI catches tool exceptions and
  shows them to the agent. The denied tool never runs, but `kickoff()` raises
  `PolicyDenied` only once the crew stops.
- **Tools added to a CrewAI agent mid-run are not governed.** The adapter wraps
  the tools on the crew's agents and tasks when `kickoff()` starts.

## Security

- **One shared dashboard password.** There are no user accounts, roles, or
  per-user audit trail. See the [security model](security.md).
- **Redaction works on key names.** A secret inside free text, such as a prompt
  or an exception's message, is not caught.

## Sample agents

The demos use scripted model responses by default, so they cost nothing and
reproduce exactly. Pass `--live` to use a real model, through OpenAI or a local
Ollama server. See the [demo guide](../demos/_shared/README.md).
