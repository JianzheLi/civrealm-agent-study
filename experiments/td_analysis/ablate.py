"""Instrument planner delivery for one isolated episode process."""
import json


def install(mode):
    from civflow.operators import OperatorSuite
    from civflow.llm import LLMNodeClient
    planner = OperatorSuite.tactical_turn_planner
    build = OperatorSuite._build_step_messages
    send = LLMNodeClient.invoke_messages

    def plan(self, system_prompt, **kwargs):
        client = self.llm
        event = dict(decision=kwargs["decision_id"], parsed=False, payload=False, sent=False)
        client.plan_event = event
        client.plan_text = ""
        try:
            if mode == "pruned":
                return ""
            if mode == "off":
                return "" if "Return ONLY one sentence of plain text." in system_prompt else None
            prompt = system_prompt.replace("Return ONLY one sentence of plain text.", "")
            prompt += ' Return a JSON object with one string field "turn_plan".'
            client.plan_text = planner(self, system_prompt=prompt, **kwargs)
            event["parsed"] = bool(client.plan_text.strip())
            return client.plan_text
        finally:
            client.plan_log.append(event)

    def messages(self, system_prompt, payload, decision_id):
        msgs, aligned = build(self, system_prompt, payload, decision_id)
        event = getattr(self.llm, "plan_event", None)
        if event and event["decision"] == decision_id and event["parsed"]:
            text = self.llm.plan_text
            if payload.get("turn_plan") == text:
                event["payload"] = True
                if mode == "sent" and text not in msgs[-1]["content"]:
                    msgs[-1] = dict(msgs[-1], content=msgs[-1]["content"] + "\nTurn plan: " + text)
        return msgs, aligned

    def invoke(self, node_name, messages, **kwargs):
        event = getattr(self, "plan_event", None)
        if (event and event["decision"] == kwargs["decision_id"] and event["parsed"]
                and node_name.startswith(("td_r5_", "td_r6_")) and not node_name.endswith("_repair")):
            content = messages[-1]["content"]
            event["sent"] = (self.plan_text in content or
                             json.dumps(self.plan_text, ensure_ascii=False)[1:-1] in content)
        return send(self, node_name, messages, **kwargs)

    OperatorSuite.tactical_turn_planner = plan
    OperatorSuite._build_step_messages = messages
    LLMNodeClient.invoke_messages = invoke
