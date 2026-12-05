// Synthetic data only: quotes from fixtures/patients/p01, plus two invented portal answers.
import type {
  AnswerSubmission, ClinicalFact, ConversationInfo, FollowUpQuestion, ProviderSessionView,
  QuestionBatch, SessionState, SourceMessage, Summary, TimelineRow,
} from "./types";

export const messages: SourceMessage[] = [
  {
    "id": "6f52a2fc-9ae7-5640-9bc6-8cc9f8de4bf0",
    "source": "chatgpt",
    "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
    "chat_title": "Itchy elbows",
    "role": "user",
    "timestamp": "2026-07-14T14:00:00.000Z",
    "text": "Hi! I have an itchy red rash in the creases of both elbows. It started about two weeks ago. What usually helps with this kind of itch?"
  },
  {
    "id": "5a5bb457-f270-5579-857e-b7d918d75eee",
    "source": "chatgpt",
    "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
    "chat_title": "Itchy elbows",
    "role": "assistant",
    "timestamp": "2026-07-14T14:03:20.000Z",
    "text": "I can't diagnose this, but I can share general information. This could be a flare of atopic dermatitis. Rashes in the elbow creases are commonly seen with it, though other skin conditions can look similar. A clinician can examine the skin and tell you for sure, and they can suggest treatments suited to you."
  },
  {
    "id": "f9c0cd22-012e-52d6-8e8a-d35f152f7504",
    "source": "chatgpt",
    "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
    "chat_title": "Itchy elbows",
    "role": "user",
    "timestamp": "2026-07-14T14:06:00.000Z",
    "text": "Okay, good to know. I have been putting hydrocortisone 1% on it and it only helps a little. Is there anything else I should know?"
  },
  {
    "id": "e65aceb2-22e2-576f-b33e-f196c2e37947",
    "source": "claude",
    "chat_id": "fb498d4f-dd9d-5243-9f1b-f4e5337d8667",
    "chat_title": "Itchy rash and poor sleep",
    "role": "user",
    "timestamp": "2026-09-10T14:14:00.000000Z",
    "text": "Hi Claude, my rash is back and it's messing with my sleep. The itching wakes me up most nights. I have not had any fever. Any general tips for getting through the night?"
  },
  {
    "id": "54bef10e-9da7-55a3-91f5-77c1064a3c08",
    "source": "claude",
    "chat_id": "fb498d4f-dd9d-5243-9f1b-f4e5337d8667",
    "chat_title": "Itchy rash and poor sleep",
    "role": "user",
    "timestamp": "2026-09-10T14:17:00.000000Z",
    "text": "Thanks, that's helpful. I had eczema as a kid. Does that matter for what's going on now?"
  },
  {
    "id": "d67e9e5a-7d05-54b2-bac5-509196749db1",
    "source": "chatgpt",
    "chat_id": "99453fd2-d0b1-5994-9919-2464f97cff45",
    "chat_title": "Preparing for a dermatology visit",
    "role": "user",
    "timestamp": "2026-11-05T14:21:00.000Z",
    "text": "Hi! I have a dermatology appointment coming up and want to be ready. This elbow rash has been going on since early spring. What should I bring or write down beforehand?"
  },
  {
    "id": "aa153cc9-04ab-5076-8348-234eedc318d8",
    "source": "chatgpt",
    "chat_id": "99453fd2-d0b1-5994-9919-2464f97cff45",
    "chat_title": "Preparing for a dermatology visit",
    "role": "user",
    "timestamp": "2026-11-05T14:24:00.000Z",
    "text": "That's helpful, thanks. My main goal is to sleep through the night without scratching. How should I bring that up with the doctor?"
  },
  {
    "id": "portal-1",
    "source": "portal",
    "chat_id": "portal-s1",
    "chat_title": "Uptake intake answers",
    "role": "user",
    "timestamp": "2026-11-20T10:00:00Z",
    "text": "Itch is about 4 out of 10 right now."
  },
  {
    "id": "portal-2",
    "source": "portal",
    "chat_id": "portal-s1",
    "chat_title": "Uptake intake answers",
    "role": "user",
    "timestamp": "2026-12-01T10:00:00Z",
    "text": "Itch is about 7 out of 10 this week."
  }
];

export const facts: ClinicalFact[] = [
  {
    "id": "f0",
    "category": "symptom",
    "name": "itchy red rash",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-07-14T14:00:00.000Z",
    "evidence": [
      {
        "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
        "message_id": "6f52a2fc-9ae7-5640-9bc6-8cc9f8de4bf0",
        "quote": "I have an itchy red rash in the creases of both elbows."
      }
    ],
    "field_ids": [
      "chief_complaint.primary_dermatology_concern",
      "subjective.presenting_concern.rash_history",
      "subjective.presenting_concern.pruritus_pain_symptoms",
      "review_of_systems.pertinent_positives_and_negatives.rash_itching_burning_pain_swelling_drainage_scaling_crusting_blistering_ulceration",
      "subjective.presenting_concern.reason_for_dermatology_evaluation"
    ]
  },
  {
    "id": "f1",
    "category": "symptom",
    "name": "rash onset",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-07-14T14:00:00.000Z",
    "evidence": [
      {
        "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
        "message_id": "6f52a2fc-9ae7-5640-9bc6-8cc9f8de4bf0",
        "quote": "It started about two weeks ago."
      }
    ],
    "field_ids": [
      "subjective.presenting_concern.history_of_present_illness"
    ]
  },
  {
    "id": "f2",
    "category": "condition",
    "name": "atopic dermatitis",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "ai_suggestion",
    "certainty": "suspected",
    "reported_at": "2026-07-14T14:03:20.000Z",
    "evidence": [
      {
        "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
        "message_id": "5a5bb457-f270-5579-857e-b7d918d75eee",
        "quote": "This could be a flare of atopic dermatitis."
      }
    ],
    "field_ids": [
      "patient_notes.conditions_researched_or_ai_suggested"
    ]
  },
  {
    "id": "f3",
    "category": "medication",
    "name": "hydrocortisone 1% cream",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-07-14T14:06:00.000Z",
    "evidence": [
      {
        "chat_id": "df3b32bf-9560-5d8b-bec2-c384350fa635",
        "message_id": "f9c0cd22-012e-52d6-8e8a-d35f152f7504",
        "quote": "I have been putting hydrocortisone 1% on it and it only helps a little."
      }
    ],
    "field_ids": [
      "subjective.treatment_and_background.treatment_history_and_response",
      "subjective.exposures_and_risk.medication_and_product_exposure_history"
    ]
  },
  {
    "id": "f4",
    "category": "symptom",
    "name": "night itching",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-09-10T14:14:00.000000Z",
    "evidence": [
      {
        "chat_id": "fb498d4f-dd9d-5243-9f1b-f4e5337d8667",
        "message_id": "e65aceb2-22e2-576f-b33e-f196c2e37947",
        "quote": "The itching wakes me up most nights."
      }
    ],
    "field_ids": [
      "subjective.presenting_concern.pruritus_pain_symptoms",
      "review_of_systems.pertinent_positives_and_negatives.psychosocial_sleep_pain_functional_impact"
    ]
  },
  {
    "id": "f5",
    "category": "symptom",
    "name": "fever",
    "attributes": {},
    "negated": true,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-09-10T14:14:00.000000Z",
    "evidence": [
      {
        "chat_id": "fb498d4f-dd9d-5243-9f1b-f4e5337d8667",
        "message_id": "e65aceb2-22e2-576f-b33e-f196c2e37947",
        "quote": "I have not had any fever."
      }
    ],
    "field_ids": [
      "subjective.treatment_and_background.pertinent_negatives",
      "review_of_systems.pertinent_positives_and_negatives.systemic_symptoms"
    ]
  },
  {
    "id": "f6",
    "category": "condition",
    "name": "childhood eczema",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-09-10T14:17:00.000000Z",
    "evidence": [
      {
        "chat_id": "fb498d4f-dd9d-5243-9f1b-f4e5337d8667",
        "message_id": "54bef10e-9da7-55a3-91f5-77c1064a3c08",
        "quote": "I had eczema as a kid."
      }
    ],
    "field_ids": [
      "subjective.condition_specific_history.eczema_atopic_dermatitis_history",
      "subjective.treatment_and_background.past_dermatologic_history"
    ]
  },
  {
    "id": "f7",
    "category": "symptom",
    "name": "rash onset",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-11-05T14:21:00.000Z",
    "evidence": [
      {
        "chat_id": "99453fd2-d0b1-5994-9919-2464f97cff45",
        "message_id": "d67e9e5a-7d05-54b2-bac5-509196749db1",
        "quote": "This elbow rash has been going on since early spring."
      }
    ],
    "field_ids": [
      "subjective.presenting_concern.history_of_present_illness"
    ]
  },
  {
    "id": "f8",
    "category": "goal",
    "name": "sleep without scratching",
    "attributes": {},
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-11-05T14:24:00.000Z",
    "evidence": [
      {
        "chat_id": "99453fd2-d0b1-5994-9919-2464f97cff45",
        "message_id": "aa153cc9-04ab-5076-8348-234eedc318d8",
        "quote": "My main goal is to sleep through the night without scratching."
      }
    ],
    "field_ids": [
      "patient_notes.patient_questions_and_goals"
    ]
  },
  {
    "id": "f9",
    "category": "symptom",
    "name": "itch",
    "attributes": {
      "severity_0_10": 4
    },
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-11-20T10:00:00Z",
    "evidence": [
      {
        "chat_id": "portal-s1",
        "message_id": "portal-1",
        "quote": "Itch is about 4 out of 10"
      }
    ],
    "field_ids": [
      "subjective.presenting_concern.pruritus_pain_symptoms"
    ]
  },
  {
    "id": "f10",
    "category": "symptom",
    "name": "itch",
    "attributes": {
      "severity_0_10": 7
    },
    "negated": false,
    "subject": "self",
    "asserted_by": "patient",
    "certainty": "confirmed",
    "reported_at": "2026-12-01T10:00:00Z",
    "evidence": [
      {
        "chat_id": "portal-s1",
        "message_id": "portal-2",
        "quote": "Itch is about 7 out of 10"
      }
    ],
    "field_ids": [
      "subjective.presenting_concern.pruritus_pain_symptoms"
    ]
  }
];

const HPI = "subjective.presenting_concern.history_of_present_illness";
const ROS = "review_of_systems.pertinent_positives_and_negatives";

export const summary: Summary = {
  subjective: [
    { field_id: "chief_complaint.primary_dermatology_concern", sentences: [
      { text: "“I have an itchy red rash in the creases of both elbows.”", fact_ids: ["f0"] },
    ] },
    { field_id: HPI, sentences: [
      { text: "Reported on 14 Jul 2026 that the rash started about two weeks earlier.", fact_ids: ["f1"] },
      { text: "Reported on 5 Nov 2026 that it has been going on since early spring.", fact_ids: ["f7"] },
      { text: "Itch rated 4/10 on 20 Nov and 7/10 on 1 Dec.", fact_ids: ["f9", "f10"] },
    ] },
    { field_id: "subjective.presenting_concern.pruritus_pain_symptoms", sentences: [
      { text: "Itching wakes the patient most nights.", fact_ids: ["f4"] },
    ] },
    { field_id: "subjective.condition_specific_history.eczema_atopic_dermatitis_history", sentences: [
      { text: "Eczema as a child.", fact_ids: ["f6"] },
    ] },
    { field_id: "subjective.treatment_and_background.treatment_history_and_response", sentences: [
      { text: "Hydrocortisone 1% helps only a little.", fact_ids: ["f3"] },
    ] },
    { field_id: ROS + ".systemic_symptoms", sentences: [{ text: "Denies fever.", fact_ids: ["f5"] }] },
  ],
  patient_notes: [
    { field_id: "patient_notes.patient_questions_and_goals", sentences: [
      { text: "Goal: sleep through the night without scratching.", fact_ids: ["f8"] },
    ] },
    { field_id: "patient_notes.conditions_researched_or_ai_suggested", sentences: [
      { text: "AI-suggested, not diagnosed: atopic dermatitis.", fact_ids: ["f2"] },
    ] },
  ],
  open_gaps: [
    { field_id: "patient_information.patient_details.dob", reason: "missing", current_evidence: [] },
    { field_id: HPI, reason: "contradictory", current_evidence: [...facts[1].evidence, ...facts[7].evidence] },
    { field_id: "subjective.treatment_and_background.family_history", reason: "missing", current_evidence: [] },
  ],
  contradictions: [
    { fact_ids: ["f1", "f7"], field_ids: [HPI], description: "Onset: “about two weeks ago” (July) vs. “since early spring” (November)." },
  ],
  provenance: {
    chats: [{"source":"chatgpt","chat_id":"df3b32bf-9560-5d8b-bec2-c384350fa635","chat_title":"Itchy elbows"},{"source":"claude","chat_id":"fb498d4f-dd9d-5243-9f1b-f4e5337d8667","chat_title":"Itchy rash and poor sleep"},{"source":"chatgpt","chat_id":"99453fd2-d0b1-5994-9919-2464f97cff45","chat_title":"Preparing for a dermatology visit"},{"source":"portal","chat_id":"portal-s1","chat_title":"Uptake intake answers"}],
    date_from: "2026-07-14T14:00:00Z",
    date_to: "2026-12-01T10:00:00Z",
  },
};

export const timeline: TimelineRow[] = ([["f9", 4], ["f10", 7]] as const).map(([id, severity]) => {
  const fact = facts.find((x) => x.id === id)!;
  return {
    date: fact.reported_at!.slice(0, 10), symptom: "itch", attribute: "severity", value: severity + "/10",
    severity, chat_id: fact.evidence[0].chat_id, message_id: fact.evidence[0].message_id, fact_id: id,
  };
});

export const conversations: ConversationInfo[] = [
  ...[{"source":"chatgpt","chat_id":"df3b32bf-9560-5d8b-bec2-c384350fa635","chat_title":"Itchy elbows"},{"source":"claude","chat_id":"fb498d4f-dd9d-5243-9f1b-f4e5337d8667","chat_title":"Itchy rash and poor sleep"},{"source":"chatgpt","chat_id":"99453fd2-d0b1-5994-9919-2464f97cff45","chat_title":"Preparing for a dermatology visit"}].map((c) => {
    const own = messages.filter((m) => m.chat_id === c.chat_id);
    return {
      ...(c as Pick<ConversationInfo, "chat_id" | "chat_title" | "source">),
      health_relevant: true, selected: true, message_count: own.length,
      first_at: own[0].timestamp, last_at: own[own.length - 1].timestamp,
    };
  }),
  {
    chat_id: "d162798a-c0ef-5859-99f0-e718508e6222", chat_title: "Vegetarian dinner party menu for six",
    source: "claude", health_relevant: false, selected: false, message_count: 2,
    first_at: "2026-08-02T14:07:00Z", last_at: "2026-08-02T14:10:00Z",
  },
];

const question = (
  id: string, answer_type: FollowUpQuestion["answer_type"], text: string, field: string, choices?: string[],
): FollowUpQuestion => ({
  id, answer_type, text, choices, kind: "form_filling", target_field_ids: [field],
  clinical_rationale: "Closes an open intake field.", evidence_snippets: [], sources: [], priority: 2,
});

const rounds: FollowUpQuestion[][] = [
  [
    question("q1", "date", "About when did the elbow rash first start?", HPI),
    question("q2", "scale", "In the past week, how bad was the itch at its worst? (0 = none, 10 = worst)", "subjective.presenting_concern.pruritus_pain_symptoms"),
    question("q3", "yes_no", "Has anyone in your family had eczema, asthma or hay fever?", "subjective.treatment_and_background.family_history"),
  ],
  [
    { ...question("q6", "choice", "In the past month, have you had any of these?", ROS + ".systemic_symptoms",
      ["Fever or chills", "Feeling very tired", "Losing weight without trying", "Joint pain or swelling", "Night sweats",
        "None of these", "Not sure", "Prefer not to say"]), multiple: true },
    question("q4", "choice", "How often do you use a moisturizer?", "subjective.exposures_and_risk.medication_and_product_exposure_history", ["Daily", "A few times a week", "Rarely", "Not sure", "Prefer not to say"]),
    question("q5", "free_text", "Is there anything that makes the rash worse?", HPI),
  ],
];

let selected = false;
let round = 0;
let readyAt = 0;
let history: QuestionBatch["history"] = [];

export function resetChat() {
  selected = false;
  round = 0;
  readyAt = 0;
  history = [];
}

export function selectChat() {
  selected = true;
}

export function chatState(): SessionState {
  if (!selected) return "INGESTED";
  if (round < rounds.length) return "QUESTIONING";
  return Date.now() < readyAt ? "COMPLETE" : "RENDERED";
}

export function chatBatch(id: string): QuestionBatch {
  const state = chatState();
  const working = selected && Date.now() < readyAt;
  const questions = !working && state === "QUESTIONING"
    ? rounds[round].filter((q) => !history.some((turn) => turn.answer.question_id === q.id))
    : [];
  return {
    session_id: id, state, round: selected ? Math.min(round + 1, rounds.length) : 0,
    working, remaining_in_batch: questions.length, history,
    questions: questions.map(({ id, kind, text, answer_type, choices, multiple, priority }) => ({
      id, kind, text, answer_type, choices, multiple, priority,
    })),
  };
}

export function saveChatAnswers(id: string, submitted: AnswerSubmission[]) {
  const { questions } = chatBatch(id);
  const turns = questions.flatMap((q) => {
    const answer = submitted.find((a) => a.question_id === q.id);
    return answer ? [{ question: q.text, answer }] : [];
  });
  history = [...history, ...turns];
  if (turns.length && turns.length === questions.length) {
    round += 1;
    readyAt = Date.now() + 750;
  }
}

export const providerView: ProviderSessionView = {
  session_id: "demo", state: "RENDERED", summary, facts, timeline, messages,
  questions: rounds.flat(), answers: [],
};
