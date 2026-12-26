// A deliberately small data interpreter. Never evaluate arbitrary JS or require a plugin.
const member = (node) => ["MemberExpression", "OptionalMemberExpression"].includes(node?.type);
const literal = (node) => ["StringLiteral", "NumericLiteral", "BooleanLiteral"].includes(node?.type);
function nameOf(node, computed) {
  if (literal(node)) return String(node.value);
  if (!computed && node?.type === "Identifier") return node.name;
}

export function property(node) {
  return member(node) ? nameOf(node.property, node.computed) : nameOf(node, false);
}

function label(node) {
  if (literal(node)) return JSON.stringify(node.value).slice(0, 80);
  if (node?.type === "UnaryExpression" && node.operator === "!") return "!" + label(node.argument);
  if (node?.type === "BinaryExpression" || node?.type === "LogicalExpression")
    return label(node.left) + " " + node.operator + " " + label(node.right);
  if (member(node)) return label(node.object) + "." + (property(node) ?? "?");
  if (node?.type === "ThisExpression") return "this";
  return node?.name ?? "?";
}

function assignment(path) {
  const b = path.scope.getBinding(path.node.name);
  if (!b?.path.isVariableDeclarator()) return;
  const init = b.path.get("init");
  if (init.node && b.constant && init.node.end <= path.node.start) return init;
  if (init.node || b.constantViolations.length !== 1) return;
  const w = b.constantViolations[0];
  if (
    !w.isAssignmentExpression({ operator: "=" }) ||
    w.node.end > path.node.start ||
    w.getFunctionParent() !== path.getFunctionParent()
  )
    return;
  // Do not infer a value from a write in a sibling branch.
  const part = w.getStatementParent();
  for (let parent = w.parentPath; parent; parent = parent.parentPath) {
    if (
      parent.isConditionalExpression() ||
      parent.isLogicalExpression() ||
      parent.isIfStatement() ||
      parent.isLoop()
    )
      return;
    if (parent === part) break;
  }
  if (part === path.getStatementParent() || part.parentPath === path.getStatementParent().parentPath)
    return w.get("right");
}

function helper(path) {
  if (!path.isCallExpression()) return;
  const fn = path.get("callee");
  if (label(fn.node) === "Object.assign" && !fn.scope.hasBinding("Object", true)) return "merge";
  if (!fn.isIdentifier()) return;
  const target = fn.scope.getBinding(fn.node.name)?.path;
  if (target?.isVariableDeclarator()) {
    const init = target.node.init;
    if (label(init?.type === "LogicalExpression" ? init.left : init) === "Object.assign") return "merge";
  }
  if (!target?.isFunctionDeclaration() || target.node.params.length !== 3) return;
  const [obj, key, val] = target.node.params;
  const ret = target.node.body.body.at(-1)?.argument;
  const [test, result] = ret?.expressions ?? [];
  const write = test?.alternate;
  if (
    test?.type === "ConditionalExpression" &&
    label(test.consequent.callee) === "Object.defineProperty" &&
    write?.left?.object?.name === obj.name &&
    write.left.computed &&
    write.left.property.name === key.name &&
    write.right?.name === val.name &&
    result?.name === obj.name
  )
    return "put";
}

function exported(path, load) {
  const callee = path.get("callee");
  const id = path.node.arguments[0];
  if (!callee.isIdentifier() || id?.type !== "NumericLiteral") return;
  const factory = callee.scope.getBinding(callee.node.name)?.path;
  if (
    !factory ||
    factory.key !== 2 ||
    factory.listKey !== "params" ||
    !factory.parentPath.parentPath.isExpressionStatement()
  )
    return;
  const unit = load(id.value);
  if (!unit?.root.isFunction() || !unit.root.get("body").isBlockStatement()) return;
  const first = unit.root.node.params[0]?.name;
  const assignments = unit.root.get("body.body").filter((p) => {
    const expr = p.node.expression;
    return (
      expr?.type === "AssignmentExpression" &&
      expr.operator === "=" &&
      label(expr.left) === first + ".exports"
    );
  });
  if (assignments.length === 1) return assignments[0].get("expression.right");
}

const combine = (...parts) => parts.filter(Boolean).join(" && ");
const negate = (test) => (/^[\w$.]+$/.test(test) ? "!" + test : "!(" + test + ")");
const objectKey = (p) => nameOf(p.node.key, p.node.computed);

// Babel may lower a computed object to (tmp={}, put(tmp,k,v), ..., tmp).
function sequence(p) {
  const entries = p.get("expressions");
  const last = entries.pop();
  if (!last.isIdentifier()) return;
  const fields = [];
  let base;
  for (const entry of entries) {
    const put = helper(entry) === "put";
    const [target, key, value] = put ? entry.get("arguments") : [entry];
    if (!target) return;
    if (
      !base &&
      target.isAssignmentExpression({ operator: "=" }) &&
      target.node.left.name === last.node.name
    ) {
      base = target.get("right");
    } else if (!put || !base || !target.isIdentifier({ name: last.node.name })) return;
    if (put && key && value) fields.push({ key, value });
  }
  if (base) return { base, fields };
}

export function parameters(call, load, location) {
  const fields = [],
    unknown = new Set(),
    references = new Set();
  let budget = 3000;
  // Resolve a member by following only statically named imports and own object properties.
  function lookup(p, keys = [], depth = 0) {
    if (!p?.node || depth > 32 || --budget < 0) return [];
    const next = (q, rest = keys) => lookup(q, rest, depth + 1);
    if (p.isIdentifier()) return next(assignment(p));
    if (p.isSequenceExpression()) {
      const seq = sequence(p);
      if (!seq) return next(p.get("expressions").at(-1));
      for (const f of seq.fields.reverse()) {
        if (literal(f.key.node) && String(f.key.node.value) === keys[0])
          return next(f.value, keys.slice(1));
      }
      return next(seq.base);
    }
    if (p.isAssignmentExpression({ operator: "=" })) return next(p.get("right"));
    if (member(p.node)) {
      const key = property(p.node);
      return key ? next(p.get("object"), [key, ...keys]) : [];
    }
    if (p.isConditionalExpression()) {
      const test = label(p.node.test);
      return ["consequent", "alternate"].flatMap((side, i) =>
        next(p.get(side)).map((r) => ({
          ...r,
          condition: combine(i ? negate(test) : test, r.condition),
        })),
      );
    }
    if (p.isCallExpression()) {
      if (helper(p) === "merge") {
        for (const arg of p.get("arguments").reverse()) {
          const values = next(arg);
          if (values.length) return values;
        }
        return [];
      }
      return next(exported(p, load));
    }
    if (keys.length && p.isObjectExpression()) {
      for (const field of p.get("properties").reverse()) {
        if (field.isSpreadElement()) {
          const values = next(field.get("argument"));
          if (values.length) return values;
        } else if (field.isObjectProperty() && objectKey(field) === keys[0]) {
          return next(field.get("value"), keys.slice(1));
        }
      }
    }
    if (keys.length) return [];
    if (literal(p.node)) return [{ value: p.node.value, module: location(p).module }];
    if (p.isUnaryExpression({ operator: "!" }) && literal(p.node.argument))
      return [{ value: !p.node.argument.value, module: location(p).module }];
    return [];
  }
  function field(key, value, condition) {
    const keys = typeof key === "string" ? [{ value: key }] : lookup(key);
    if (!keys.length) {
      unknown.add("key");
      if (member(key?.node)) references.add(label(key.node));
      return;
    }
    const values = lookup(value);
    if (!values.length) values.push({ value: null });
    for (const k of keys) {
      if (!condition && !k.condition && keys.length === 1) {
        for (let i = fields.length - 1; i >= 0; --i) {
          if (fields[i].key === String(k.value)) fields.splice(i, 1);
        }
      }
      for (const v of values) {
        const guard = combine(condition, k.condition, v.condition);
        fields.push({
          key: String(k.value),
          value: v.value,
          condition: guard,
          module: v.module,
          keyModule: k.module,
          reference: member(value.node) ? label(value.node) : undefined,
        });
      }
    }
  }
  function collect(p, condition = "", depth = 0) {
    if (!p?.node || depth > 32 || --budget < 0) return unknown.add("expression");
    const step = (q, c = condition) => collect(q, c, depth + 1);
    if (p.isIdentifier()) return step(assignment(p));
    if (p.isSequenceExpression()) {
      const seq = sequence(p);
      if (!seq) return unknown.add("sequence");
      step(seq.base);
      for (const f of seq.fields) field(f.key, f.value, condition);
      return;
    }
    if (p.isAssignmentExpression({ operator: "=" })) return step(p.get("right"));
    if (p.isObjectExpression()) {
      for (const k of p.get("properties")) {
        if (k.isSpreadElement()) step(k.get("argument"));
        else if (k.isObjectProperty()) field(objectKey(k) ?? k.get("key"), k.get("value"), condition);
        else unknown.add("property");
      }
      return;
    }
    if (p.isConditionalExpression()) {
      const test = label(p.node.test);
      step(p.get("consequent"), combine(condition, test));
      return step(p.get("alternate"), combine(condition, negate(test)));
    }
    if (p.isLogicalExpression({ operator: "&&" }))
      return step(p.get("right"), combine(condition, label(p.node.left)));
    const kind = helper(p);
    if (kind === "merge") {
      for (const arg of p.get("arguments")) step(arg);
    } else if (kind === "put") {
      const [obj, key, value] = p.get("arguments");
      step(obj);
      if (key && value) field(key, value, condition);
    } else unknown.add("expression");
  }
  let arg = call.get("arguments")[0];
  if (arg?.isIdentifier()) arg = assignment(arg);
  const props = arg?.isObjectExpression() ? arg.get("properties") : [];
  const params = props.findLast((p) => p.isObjectProperty() && objectKey(p) === "params");
  if (props.some((p) => p.isSpreadElement() || p.node.computed)) unknown.add("override");
  if (params) collect(params.get("value"));
  else unknown.add("params");
  return { fields, unknown: [...unknown], references: [...references] };
}
