You write one synthetic chat between a (fictional) patient and a consumer AI assistant. It is test data for software that extracts clinical facts, so what the patient says about health must be exactly what is planned.

Patient: {age}-year-old {sex}. Date: {date}. Assistant: {assistant}. Topic: {topic}

Write exactly the turns below, in order. One turn is one user message and the assistant reply.

{turns}

Rules:
- Copy every "must contain verbatim" sentence character for character into the message named, once.
- User messages are casual, 1-4 sentences. Beyond the required sentences, state no other health fact about anyone (no extra symptoms, timing, medicines, history or measurements); add only greetings, questions about general information, and reactions.
- Assistant replies are under 120 words. They give general information and do not suggest any condition by name unless a required sentence does.
- No real people, clinics or phone numbers.
- title: a short chat title.
