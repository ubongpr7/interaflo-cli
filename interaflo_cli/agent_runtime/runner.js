const readline = require("readline");
const vm = require("vm");

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
const pending = new Map();
let nextId = 1;
let started = false;
let callCount = 0;
let maxCalls = 200;

function send(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

function call(tool, args) {
  callCount += 1;
  if (callCount > maxCalls) {
    return Promise.reject(new Error(`Program call budget exceeded (${maxCalls}).`));
  }
  const id = String(nextId++);
  send({ type: "call", id, tool, arguments: args || {} });
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

function service(name) {
  return new Proxy(Object.freeze({}), {
    get(_target, property) {
      if (typeof property !== "string" || property === "then") return undefined;
      return (args) => call(`${name}.${property}`, args || {});
    },
  });
}

const projects = Object.freeze({
  list: (args) => call("project_management.list_pm_projects", args),
  get: (args) => call("project_management.get_pm_project", args),
  goals: Object.freeze({
    list: (args) => call("project_management.list_pm_project_goals", args),
    get: (args) => call("project_management.get_pm_project_goal", args),
    getContent: (args) => call("project_management.get_pm_project_goal_page", args),
    getReviewContext: (args) => call("project_management.get_pm_project_goal_review_context", args),
    create: (args) => call("project_management.create_pm_project_goal", args),
    review: (args) => call("project_management.review_pm_project_goal", args),
    transition: (args) => call("project_management.transition_pm_goal", args),
  }),
});

const sdk = Object.freeze({
  call,
  service,
  users: service("users"),
  osDomain: service("os_domain"),
  creativeOs: service("creative_os"),
  projectManagement: service("project_management"),
  projects,
});

async function execute(program) {
  if (started) return;
  started = true;
  try {
    const context = vm.createContext({
      interaflow: sdk,
      JSON,
      Promise,
      Math,
      Date,
      console: Object.freeze({
        log: (...values) => process.stderr.write(`${values.map(String).join(" ")}\n`),
      }),
    });
    const source = `(async () => {\n${program.code}\n})()`;
    const result = await vm.runInContext(source, context, { timeout: 1000 });
    if (pending.size) {
      throw new Error("Program returned with Interaflow calls still pending. Await all calls and verify their results before reporting completion.");
    }
    send({ type: "result", result });
  } catch (error) {
    send({ type: "error", error: error && error.stack ? error.stack : String(error) });
  } finally {
    input.close();
  }
}

input.on("line", (line) => {
  let message;
  try {
    message = JSON.parse(line);
  } catch (error) {
    send({ type: "error", error: "Invalid runner message." });
    return;
  }
  if (message.type === "program") {
    maxCalls = Math.max(1, Math.min(Number(message.max_calls || 200), 1000));
    void execute(message);
    return;
  }
  if (message.type === "response") {
    const waiter = pending.get(String(message.id));
    if (!waiter) return;
    pending.delete(String(message.id));
    if (message.error) waiter.reject(new Error(message.error));
    else waiter.resolve(message.result);
  }
});
