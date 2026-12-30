import { useState } from 'react';

/**
 * The first question, before onboarding or a resumed process: the name and the form of address.
 * Shown only while the profile is missing one of them (Dec 2026: gender was empty for 35 of 37 volunteers,
 * so women were addressed in the masculine, and the coach never used the client's name).
 */
interface AboutYouScreenProps {
  defaultName: string;
  defaultGender: 'male' | 'female' | null;
  onSave: (name: string, gender: 'male' | 'female') => Promise<void>;
}

const FONT = { fontFamily: "'Heebo', sans-serif" };

export function AboutYouScreen({ defaultName, defaultGender, onSave }: AboutYouScreenProps) {
  const [name, setName] = useState(defaultName);
  const [gender, setGender] = useState<'male' | 'female' | null>(defaultGender);
  const [saving, setSaving] = useState(false);
  const canSave = name.trim().length > 0 && gender !== null && !saving;

  const submit = async () => {
    if (!canSave || !gender) return;
    setSaving(true);
    try {
      await onSave(name.trim(), gender);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex-1 overflow-y-auto" dir="rtl">
      <form
        className="max-w-[520px] mx-auto px-6 py-10 sm:py-14 space-y-8"
        onSubmit={(e) => { e.preventDefault(); void submit(); }}
      >
        <div className="text-center space-y-2">
          <h1 className="text-[40px] text-[#2d4658] leading-[77px]" style={{ fontFamily: "'Karantina', cursive" }}>
            נעים להכיר
          </h1>
          <p className="text-base text-[#2d4658] leading-[29px]" style={FONT}>
            שני דברים קטנים לפני שמתחילים, כדי שהשיחה תהיה אישית.
          </p>
        </div>

        <label className="block space-y-2 text-right">
          <span className="block text-[20px] font-semibold text-[#2d4658]" style={FONT}>איך לקרוא לך?</span>
          <input
            type="text"
            dir="auto"
            value={name}
            maxLength={40}
            autoComplete="given-name"
            onChange={(e) => setName(e.target.value)}
            placeholder="השם שלך"
            className="w-full px-4 py-3 rounded-xl border border-[#d2d2d2] bg-white text-base text-[#2d4658]
                       placeholder:text-[rgba(45,70,88,0.4)] focus:outline-none focus:border-[#04c4b1] text-right"
            style={FONT}
          />
        </label>

        <div className="space-y-2 text-right">
          <span className="block text-[20px] font-semibold text-[#2d4658]" style={FONT}>ואיך לפנות אליך?</span>
          <div className="grid grid-cols-2 gap-3" role="radiogroup" aria-label="איך לפנות אליך">
            {([['male', 'בלשון זכר', 'אתה'], ['female', 'בלשון נקבה', 'את']] as const).map(([id, label, pronoun]) => (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={gender === id}
                onClick={() => setGender(id)}
                className={`min-h-[60px] rounded-xl border text-base transition-colors ${gender === id
                  ? 'border-[#04c4b1] bg-[rgba(3,255,230,0.3)] text-[#2d4658]'
                  : 'border-[#d2d2d2] bg-white text-[#2d4658] hover:border-[#04c4b1]'}`}
                style={FONT}
              >
                {label} <span className="opacity-60">({pronoun})</span>
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-col items-center gap-2 pt-2">
          <button
            type="submit"
            disabled={!canSave}
            className={`w-[239px] h-[53px] rounded-xl text-base drop-shadow-[0px_8px_2.9px_rgba(0,0,0,0.12)] transition-colors ${canSave
              ? 'bg-[#9747ff] text-white hover:bg-[#8035e6]'
              : 'bg-[#d9d9d9] text-[#999] cursor-not-allowed'}`}
            style={FONT}
          >
            {saving ? '...' : 'המשך'}
          </button>
          <p className="text-xs text-[rgba(45,70,88,0.6)]" style={FONT}>אפשר לשנות את זה בכל רגע ב"החשבון שלי" בתפריט.</p>
        </div>
      </form>
    </div>
  );
}
