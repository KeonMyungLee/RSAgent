# Data-driven variant: generic rules interpret RS-PKG conditions stored in data.rspkg.kgdata.
# Same violation objects as the compiled variant (ablation: compiled vs data-driven).
package rspkg.dd

import data.rspkg.lib

kg := data.rspkg.kgdata

# ------------------------------------------------------------ per-input templates
inp_obs(c, inp) := missing if {
	c.template == "subset"
	missing := {x | some x in c.args.required} - {b | some b in object.get(inp, c.args.attr, [])}
	count(missing) > 0
}

inp_obs(c, inp) := observed if {
	c.template == "uniform_band_attr"
	attrs := object.get(inp, c.args.attr, {})
	vals := {x | some b in c.args.bands; x := object.get(attrs, b, null); x != null}
	count(vals) > 1
	observed := {b: object.get(attrs, b, null) | some b in c.args.bands}
}

inp_obs(c, inp) := object.get(inp, c.args.attr, null) if {
	c.template == "attr_equals"
	object.get(inp, c.args.attr, null) != c.args.value
}

inp_obs(c, inp) := inp[c.args.attr] if {
	c.template == "attr_not_in"
	object.get(inp, c.args.attr, null) in {x | some x in c.args.values}
}

inp_obs(c, inp) := inp[c.args.attr] if {
	c.template == "attr_not_in"
	object.get(inp, c.args.attr, null) in {x | some x in kg.lists[c.args.values_from]}
}

inp_obs(c, inp) := null if {
	c.template == "attr_not_in"
	object.get(c.args, "required", false) == true
	object.get(inp, c.args.attr, null) == null
}

# ------------------------------------------------------------ per-step templates
step_obs(c, ins, _) := [object.get(i, c.args.attr, null) | some i in ins] if {
	c.template == "equal_across_inputs"
	object.get(c.args, "compare", "") != "values"
	count(ins) >= 2
	count({object.get(i, c.args.attr, null) | some i in ins}) > 1
}

step_obs(c, ins, _) := [object.get(i, c.args.attr, null) | some i in ins] if {
	c.template == "equal_across_inputs"
	c.args.compare == "values"
	count(ins) >= 2
	count({sort({round(x) | some x in object.get(i, c.args.attr, {}); x != null}) | some i in ins}) > 1
}

step_obs(c, ins, _) := vals if {
	c.template == "distinct_across_inputs"
	vals := [object.get(i, c.args.attr, null) | some i in ins]
	count({x | some x in vals}) < count(vals)
}

step_obs(c, ins, _) := vals if {
	c.template == "ordered_across_inputs"
	vals := [object.get(i, c.args.attr, null) | some i in ins]
	count(vals) == 2
	not null in vals
	vals[0] > vals[1]
}

step_obs(c, _, params) := {c.args.param: p} if {
	c.template == "param_range"
	p := object.get(params, c.args.param, object.get(c.args, "default", null))
	not lib.in_range(p, object.get(c.args, "min", -1e308), object.get(c.args, "max", 1e308))
}

step_obs(c, _, params) := missing if {
	c.template == "param_includes"
	missing := {x | some x in c.args.required} - {x | some x in object.get(params, c.args.param, object.get(c.args, "default", null))}
	count(missing) > 0
}

step_obs(c, ins, _) := count(ins) if {
	c.template == "min_inputs"
	count(ins) < c.args.n
}

step_obs(c, ins, params) := vals if {
	c.template == "param_bands_uniform"
	count(ins) > 0
	attrs := object.get(ins[0], c.args.attr, {})
	vals := {x | some p in c.args.band_params; b := object.get(params, p, null); x := object.get(attrs, b, null); x != null}
	count(vals) > 1
}

step_obs(c, ins, params) := missing if {
	c.template == "param_bands_present"
	count(ins) > 0
	want := {b | some p in c.args.band_params; b := object.get(params, p, null); b != null}
	missing := want - {x | some x in object.get(ins[0], c.args.attr, [])}
	count(missing) > 0
}

# ------------------------------------------------------------ goal conditions (on the last step's output)
goal_fails(c, x) if {
	c.template == "attr_equals"
	x != c.args.value
}

goal_fails(c, x) if {
	c.template == "subset"
	count({r | some r in c.args.required} - {y | some y in x}) > 0
}

goal_fails(c, x) if {
	c.template == "attr_min"
	not lib.in_range(x, c.args.min, 1e308)
}

per_input := {"subset", "uniform_band_attr", "attr_equals", "attr_not_in"}

step_level := {"equal_across_inputs", "distinct_across_inputs", "ordered_across_inputs", "param_range", "param_includes", "min_inputs", "param_bands_uniform", "param_bands_present"}

# ------------------------------------------------------------ static
static_deny contains v if {
	some at in kg.attach
	at.edge_type in {"consumes", "produces"}
	c := kg.conditions[at.cond]
	c.phase == "static"
	c.template in per_input
	some step in input.plan.steps
	step.operator in {o | some o in at.ops}
	some k, inp in step.inputs
	obs := inp_obs(c, inp)
	edge := sprintf("%s -%s-> %s", [step.operator, at.edge_type, object.get(inp, "type", "?")])
	v := lib.violation(c, step.id, step.operator, edge, k, obs)
}

static_deny contains v if {
	some at in kg.attach
	at.edge_type in {"consumes", "produces"}
	c := kg.conditions[at.cond]
	c.phase == "static"
	c.template in step_level
	some step in input.plan.steps
	step.operator in {o | some o in at.ops}
	obs := step_obs(c, step.inputs, object.get(step, "params", {}))
	v := lib.violation(c, step.id, step.operator, sprintf("%s -%s-> *", [step.operator, at.edge_type]), null, obs)
}

static_deny contains v if {
	some at in kg.attach
	at.edge_type == "consumes"
	c := kg.conditions[at.cond]
	c.template == "band_roles"
	some step in input.plan.steps
	step.operator in {o | some o in at.ops}
	params := object.get(step, "params", {})
	want := object.get(c.args.definitions, object.get(params, c.args.index_param, null), null)
	want != null
	some j, p in c.args.band_params
	band := object.get(params, p, null)
	role := object.get(c.args.roles, band, null)
	role != want[j]
	obs := {"param": p, "band": band, "role": role, "expected": want[j], "index": object.get(params, c.args.index_param, null)}
	v := lib.violation(c, step.id, step.operator, sprintf("%s -consumes-> *", [step.operator]), null, obs)
}

static_deny contains v if {
	some at in kg.attach
	at.edge_type == "consumes"
	c := kg.conditions[at.cond]
	c.template == "band_roles"
	some step in input.plan.steps
	step.operator in {o | some o in at.ops}
	idx := object.get(object.get(step, "params", {}), c.args.index_param, null)
	not idx in {k | some k, _ in c.args.definitions}
	v := lib.violation(c, step.id, step.operator, sprintf("%s -consumes-> *", [step.operator]), null, {"index": idx})
}

static_deny contains v if {
	some at in kg.attach
	at.edge_type == "precedes"
	c := kg.conditions[at.cond]
	some i, step in input.plan.steps
	step.operator in {o | some o in at.ops}
	not lib.preceded_by(input.plan.steps, i, c.args.before)
	v := lib.violation(c, step.id, step.operator, sprintf("%s -precedes-> %s", [c.args.before, step.operator]), null, null)
}

static_deny contains v if {
	some at in kg.attach
	at.edge_type == "realizes"
	c := kg.conditions[at.cond]
	input.plan.goal == at.product
	steps := input.plan.steps
	count(steps) > 0
	last := steps[count(steps) - 1]
	goal_fails(c, object.get(last.output, c.args.attr, null))
	v := lib.violation(c, last.id, last.operator, sprintf("%s -realizes-> %s", [at.dtype, at.product]), null, object.get(last.output, c.args.attr, null))
}

static_deny contains v if {
	some step in input.plan.steps
	some k, inp in step.inputs
	not object.get(inp, "type", null) in {t | some t in object.get(kg.accepted_types, step.operator, [])}
	edge := sprintf("%s -consumes-> %s", [step.operator, object.get(inp, "type", "?")])
	v := lib.violation(kg.type_condition, step.id, step.operator, edge, k, object.get(inp, "type", null))
}

# ------------------------------------------------------------ runtime
runtime_deny contains v if {
	some at in kg.attach
	c := kg.conditions[at.cond]
	c.phase == "runtime"
	c.template == "stat_range"
	input.step.operator in {o | some o in at.ops}
	x := object.get(object.get(input.output, "stats", {}), c.args.stat, null)
	not lib.in_range(x, object.get(c.args, "min", -1e308), object.get(c.args, "max", 1e308))
	edge := sprintf("%s -%s-> %s", [input.step.operator, at.edge_type, object.get(input.output, "type", "?")])
	v := lib.violation(c, input.step.id, input.step.operator, edge, null, {c.args.stat: x})
}

runtime_deny contains v if {
	some at in kg.attach
	c := kg.conditions[at.cond]
	c.phase == "runtime"
	c.template == "value_set"
	input.step.operator in {o | some o in at.ops}
	vals := object.get(object.get(input.output, "stats", {}), "unique", null)
	vals != null
	bad := {x | some x in vals; not x in {a | some a in c.args.allowed}}
	count(bad) > 0
	edge := sprintf("%s -%s-> %s", [input.step.operator, at.edge_type, object.get(input.output, "type", "?")])
	v := lib.violation(c, input.step.id, input.step.operator, edge, null, bad)
}

runtime_deny contains v if {
	some at in kg.attach
	c := kg.conditions[at.cond]
	c.phase == "runtime"
	c.template == "equal_across_inputs"
	input.step.operator in {o | some o in at.ops}
	count(input.inputs) >= 2
	count({object.get(i, c.args.attr, null) | some i in input.inputs}) > 1
	observed := [object.get(i, c.args.attr, null) | some i in input.inputs]
	v := lib.violation(c, input.step.id, input.step.operator, sprintf("%s -%s-> *", [input.step.operator, at.edge_type]), null, observed)
}
