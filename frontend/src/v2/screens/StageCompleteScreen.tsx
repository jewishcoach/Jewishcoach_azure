import { useState } from 'react';
import { Lightbulb, Share2, Download, Heart, Gift, Copy, Check, ThumbsUp, ThumbsDown } from 'lucide-react';
import { useAuth } from '@clerk/clerk-react';
import { MACRO_STAGES, type StageSummaryPayload } from '../types';
import { fetchDeepAnalysis, sendStageFeedback, type DeepViewLetter } from '../services/api';

const TREE_IMAGES: Record<string, string> = {
  identification: '/trees/tree-identification.png',
  discovery: '/trees/tree-discovery.png',
  kamaz: '/trees/tree-self-discovery.png',
  choice: '/trees/tree-kamaz.png',
  vision: '/trees/tree-vision.png',
};

interface StageCompleteScreenProps {
  summary: StageSummaryPayload;
  onContinue: (personalStatement?: string) => void;
  language: string;
  userMessages?: string[];
  conversationId?: number | string | null;
  /** V3 couple process: the next step is a shared screen, not the next stage */
  continueLabel?: string;
  nextStepText?: string;
  extraAction?: { label: string; onClick: () => void };
  /** the client's gender and name (Dec 2026): this screen was masculine-only and impersonal */
  gender?: string | null;
  name?: string | null;
}

export function StageCompleteScreen({
  summary, onContinue, language, userMessages, conversationId, continueLabel, nextStepText, extraAction, gender, name,
}: StageCompleteScreenProps) {
  const isHe = language.startsWith('he');
  const fem = gender === 'female';
  const { getToken } = useAuth();
  const [personalStatement, setPersonalStatement] = useState('');
  const [deepView, setDeepView] = useState<DeepViewLetter | null>(null);
  const [loadingGift, setLoadingGift] = useState(false);
  const [giftError, setGiftError] = useState(false);
  const [letterCopied, setLetterCopied] = useState<'ok' | 'fail' | null>(null);
  const isLastStage = !summary.next_stage_id;
  // a short 👍/👎 per stage (Dec 2026 volunteer test: no way to hear from users who stopped)
  const [fbScore, setFbScore] = useState<1 | -1 | null>(null);
  const [fbComment, setFbComment] = useState('');
  const [fbState, setFbState] = useState<'idle' | 'sending' | 'sent' | 'error'>('idle');
  const sendFeedback = async (score: 1 | -1, comment?: string) => {
    if (!conversationId) return;
    setFbState('sending');
    try {
      await sendStageFeedback(getToken, conversationId, summary.stage_id, score, comment);
      setFbState(comment ? 'sent' : 'idle');
    } catch {
      setFbState('error');
    }
  };
  // the stage that was just completed — its number of the 5 and its line (was fixed to stage 1 on every screen)
  const stageIdx = Math.max(0, MACRO_STAGES.findIndex((m) => m.id === summary.stage_id));
  const stageMeta = MACRO_STAGES[stageIdx];

  const insightLabels = isHe
    ? ['מה גיליתי', 'מה מנהל אותי כרגע', 'מה אני מבקש לבחור', 'משפט לקחת איתי']
    : ['What I discovered', 'What drives me now', 'What I choose', 'A sentence to carry'];

  const treeImage = TREE_IMAGES[summary.stage_id] || TREE_IMAGES.identification;

  // the personality letter as plain text, for copying (user, Nov 9: "לאפשר העתקה של ניתוח האישיות")
  const letterText = (d: DeepViewLetter) => [
    isHe ? 'המבט שלי עליך — בני' : 'How I See You — Beni',
    '',
    d.letter.trim(),
    ...(d.journey_milestones.length ? ['', isHe ? 'מה גילית על עצמך:' : 'What you discovered about yourself:'] : []),
    ...d.journey_milestones.map((m) => `• ${m.stage_name}: ${m.what_emerged}${m.user_quote ? ` ("${m.user_quote}")` : ''}`),
    ...(d.closing_word ? ['', d.closing_word.trim()] : []),
  ].join('\n');

  const copyLetter = async (d: DeepViewLetter) => {
    const text = letterText(d);
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch {
      // older phones / no clipboard permission: the select-and-copy fallback
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch { ok = false; }
      document.body.removeChild(ta);
    }
    setLetterCopied(ok ? 'ok' : 'fail');
    window.setTimeout(() => setLetterCopied(null), 2500);
  };

  return (
    <div className="flex-1 overflow-y-auto pb-14 lg:pb-0" dir="rtl">
      <div className="max-w-[670px] mx-auto px-4 py-6 space-y-6">
        {/* Task progress bar */}
        <div className="bg-white border-b border-[#e0ddd8] rounded-t-xl px-6 py-4 flex items-center justify-between">
          <div className="text-right">
            <p className="text-[10px] uppercase tracking-wide text-[#6b6b6b] font-semibold" style={{ fontFamily: "'Assistant', sans-serif" }}>
              {isHe ? 'משימת היום' : "Today's task"}
            </p>
            <p className="text-[17px] font-semibold text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
              {stageMeta ? (isHe ? stageMeta.description_he : stageMeta.description_en) : ''}
            </p>
          </div>
          <div className="text-center">
            <p className="text-[10px] text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
              {isHe ? 'משימה' : 'Task'}
            </p>
            <p className="text-lg font-semibold text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
              {stageIdx + 1}/{MACRO_STAGES.length}
            </p>
          </div>
        </div>

        {/* Tree illustration */}
        <div className="flex justify-center py-4">
          <img
            src={treeImage}
            alt=""
            className="h-[140px] w-auto object-contain mix-blend-multiply"
          />
        </div>

        {/* Title */}
        <h2
          className="text-[40px] text-center text-[#2d4658]"
          style={{ fontFamily: "'Karantina', cursive", lineHeight: '77px' }}
        >
          {isHe
            ? `${name ? `${name}, ` : ''}סיימת את שלב ״${summary.stage_title}״`
            : `You completed the "${summary.stage_title}" stage`}
        </h2>

        {/* Insight card */}
        <div className="rounded-xl overflow-hidden shadow-[0px_0px_3.35px_rgba(0,0,0,0.08)]">
          {/* Card header */}
          <div className="bg-[#2d4658] px-4 py-3 flex items-center gap-2 justify-end">
            <span className="text-[13px] font-semibold text-white" style={{ fontFamily: "'Heebo', sans-serif" }}>
              {isHe ? 'כרטיס התובנה שלך' : 'Your Insight Card'}
            </span>
            <Lightbulb size={20} className="text-[#03ffe6]" />
          </div>

          {/* Card body */}
          <div className="bg-white p-6 space-y-5">
            {/* Insight sections */}
            <div className="space-y-4">
              {summary.insights.map((insight, idx) => (
                <div key={idx} className="text-right">
                  <p className="text-[10px] font-medium uppercase text-[#01897b] leading-[15px]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                    {insightLabels[idx] ?? (isHe ? 'תובנה' : 'Insight')}
                  </p>
                  <p className="text-sm text-[#2d4658] leading-[22.75px]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                    {insight}
                  </p>
                </div>
              ))}
            </div>

            {/* "משפט לקחת איתי" highlighted */}
            {summary.insights.length >= 4 && (
              <div className="bg-[#f6f4f0] rounded-xl px-4 py-3 text-right">
                <p className="text-[10px] font-bold uppercase text-[#01897b] tracking-wider" style={{ fontFamily: "'Heebo', sans-serif" }}>
                  {isHe ? 'משפט לקחת איתי' : 'A sentence to carry'}
                </p>
                <p className="text-sm font-medium text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                  {summary.insights[3]}
                </p>
              </div>
            )}

            {/* Personal statement input */}
            <div className="text-right">
              <p className="text-[10px] uppercase text-[#01897b]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {isHe ? 'משפט שאני רוצה להגיד לעצמי' : 'A sentence I want to tell myself'}
              </p>
              <input
                type="text"
                value={personalStatement}
                onChange={(e) => setPersonalStatement(e.target.value)}
                placeholder={isHe ? (fem ? 'כתבי את המשפט שלך כאן' : 'כתוב את המשפט שלך כאן') : 'Write your statement here'}
                className="w-full mt-1 px-4 py-3 rounded-xl border border-[#00a696] text-sm text-[#2d4658]
                           placeholder:text-[rgba(45,70,88,0.4)] focus:outline-none
                           shadow-[0px_0px_6.7px_0px_rgba(0,0,0,0.08)] text-right"
                style={{ fontFamily: "'Heebo', sans-serif" }}
              />
            </div>
          </div>

          {/* Card footer */}
          <div className="bg-[#2d4658] px-4 py-3 text-center">
            <p className="text-[13px] font-semibold text-white" style={{ fontFamily: "'Heebo', sans-serif" }}>
              {isHe ? (fem ? 'את יכולה ללכת ולחזור מתי שתרצי. המידע נשמר אוטומטית.' : 'אתה יכול ללכת ולחזור מתי שתרצה. המידע נשמר אוטומטית.') : 'You can come and go anytime. Data is saved automatically.'}
            </p>
          </div>
        </div>

        {/* Action buttons (share/save) */}
        <div className="flex items-center justify-center gap-4 pt-2">
          <button
            type="button"
            onClick={() => {
              const insightsText = summary.insights.join('\n');
              const userText = userMessages?.length
                ? `\n\n${isHe ? 'מה שכתבתי:' : 'What I wrote:'}\n${userMessages.slice(-3).join('\n')}`
                : '';
              if (navigator.share) {
                navigator.share({
                  title: isHe ? 'כרטיס התובנה שלי' : 'My Insight Card',
                  text: insightsText + userText,
                });
              }
            }}
            className="flex items-center gap-2 px-5 py-2.5 rounded-xl border border-[#03ffe6] text-sm text-[#2d4658] hover:bg-[rgba(3,255,230,0.05)] transition-colors"
            style={{ fontFamily: "'Heebo', sans-serif" }}
          >
            <Share2 size={16} className="text-[#03ffe6]" />
            <span>{isHe ? 'שיתוף' : 'Share'}</span>
          </button>
          <button
            type="button"
            onClick={() => {
              const text = summary.insights.join('\n');
              const blob = new Blob([text], { type: 'text/plain' });
              const url = URL.createObjectURL(blob);
              const a = document.createElement('a');
              a.href = url;
              a.download = `insight-${summary.stage_id}.txt`;
              a.click();
              URL.revokeObjectURL(url);
            }}
            className="flex items-center gap-2 px-5 py-2.5 rounded-xl border border-[#03ffe6] text-sm text-[#2d4658] hover:bg-[rgba(3,255,230,0.05)] transition-colors"
            style={{ fontFamily: "'Heebo', sans-serif" }}
          >
            <Download size={16} className="text-[#03ffe6]" />
            <span>{isHe ? 'שמירה' : 'Save'}</span>
          </button>
        </div>

        {/* Stage feedback — optional, never blocks continuing */}
        {conversationId && (
          <div className="bg-white rounded-xl border border-[#e0ddd8] px-4 py-3 text-right space-y-2" style={{ fontFamily: "'Heebo', sans-serif" }}>
            <div className="flex items-center justify-between gap-3">
              <p className="text-sm text-[#2d4658]">{isHe ? 'איך היה השלב הזה?' : 'How was this stage?'}</p>
              <div className="flex items-center gap-2">
                {([1, -1] as const).map((v) => (
                  <button
                    key={v}
                    type="button"
                    aria-label={v === 1 ? (isHe ? 'היה טוב' : 'Good') : (isHe ? 'לא היה טוב' : 'Not good')}
                    aria-pressed={fbScore === v}
                    onClick={() => { setFbScore(v); void sendFeedback(v); }}
                    className={`h-9 w-9 rounded-full border flex items-center justify-center transition-colors ${
                      fbScore === v ? 'border-[#9747ff] bg-[rgba(151,71,255,0.08)] text-[#9747ff]' : 'border-[#e0ddd8] text-[#2d4658] hover:bg-[#f6f4f0]'}`}
                  >
                    {v === 1 ? <ThumbsUp size={16} /> : <ThumbsDown size={16} />}
                  </button>
                ))}
              </div>
            </div>
            {fbScore !== null && fbState !== 'sent' && (
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={fbComment}
                  maxLength={1000}
                  onChange={(e) => setFbComment(e.target.value)}
                  placeholder={isHe ? 'רוצה להוסיף משהו? (לא חובה)' : 'Anything to add? (optional)'}
                  className="flex-1 px-3 py-2 rounded-lg border border-[#e0ddd8] text-sm text-[#2d4658] placeholder:text-[rgba(45,70,88,0.4)] focus:outline-none focus:border-[#9747ff] text-right"
                />
                <button
                  type="button"
                  disabled={!fbComment.trim() || fbState === 'sending'}
                  onClick={() => void sendFeedback(fbScore, fbComment)}
                  className="px-3 py-2 rounded-lg text-sm text-white bg-[#9747ff] hover:bg-[#8035e6] disabled:opacity-40"
                >
                  {isHe ? 'שליחה' : 'Send'}
                </button>
              </div>
            )}
            {fbState === 'sent' && <p className="text-xs text-[#01897b]">{isHe ? 'תודה, קיבלנו.' : 'Thanks, received.'}</p>}
            {fbState === 'error' && <p className="text-xs text-[#b45309]">{isHe ? 'לא נשלח, אפשר לנסות שוב.' : 'Not sent, please try again.'}</p>}
          </div>
        )}

        {/* Deep View teaser or actual gift */}
        {isLastStage && deepView ? (
          <div className="rounded-xl overflow-hidden shadow-[0px_0px_6.25px_rgba(0,0,0,0.14)]">
            <div className="bg-[#2d4658] px-4 py-3 flex items-center gap-2 justify-end">
              <span className="text-[13px] font-semibold text-white" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {isHe ? 'המבט שלי עליך — בני' : 'How I See You — Beni'}
              </span>
              <Gift size={20} className="text-[#03ffe6]" />
            </div>
            <div className="bg-white p-6 space-y-5 select-text">
              <p className="text-[15px] text-[#2d4658] leading-relaxed whitespace-pre-line text-right" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {deepView.letter}
              </p>
              {deepView.journey_milestones.length > 0 && (
                <div className="space-y-3 pt-2">
                  <p className="text-[10px] font-bold uppercase text-[#01897b] tracking-wider text-right" style={{ fontFamily: "'Heebo', sans-serif" }}>
                    {isHe ? 'מה גילית על עצמך' : 'What you discovered about yourself'}
                  </p>
                  {deepView.journey_milestones.map((m, i) => (
                    <div key={i} className="bg-[#f6f4f0] rounded-lg p-3 text-right">
                      <p className="text-xs font-semibold text-[#009081]" style={{ fontFamily: "'Heebo', sans-serif" }}>{m.stage_name}</p>
                      <p className="text-sm text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>{m.what_emerged}</p>
                      {m.user_quote && (
                        <p className="text-xs text-[rgba(45,70,88,0.6)] mt-1 italic" style={{ fontFamily: "'Heebo', sans-serif" }}>
                          &ldquo;{m.user_quote}&rdquo;
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}
              <div className="bg-[#f6f4f0] rounded-xl px-4 py-3 text-right">
                <p className="text-sm font-medium text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                  {deepView.closing_word}
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-3 pt-1">
                <button
                  type="button"
                  onClick={() => void copyLetter(deepView)}
                  className="flex items-center gap-2 h-[46px] px-6 rounded-xl bg-[#9747ff] text-white text-base font-medium hover:bg-[#8035e6] transition-colors"
                  style={{ fontFamily: "'Heebo', sans-serif" }}
                >
                  {letterCopied === 'ok' ? <Check size={18} /> : <Copy size={18} />}
                  <span>{letterCopied === 'ok' ? (isHe ? 'הועתק ✓' : 'Copied ✓') : (isHe ? 'העתקת המכתב' : 'Copy the letter')}</span>
                </button>
                {typeof navigator !== 'undefined' && 'share' in navigator && (
                  <button
                    type="button"
                    onClick={() => { navigator.share({ title: isHe ? 'המבט של בני עליי' : "Beni's view of me", text: letterText(deepView) }).catch(() => {}); }}
                    className="flex items-center gap-2 h-[46px] px-5 rounded-xl border border-[#03ffe6] text-base text-[#2d4658] hover:bg-[rgba(3,255,230,0.05)] transition-colors"
                    style={{ fontFamily: "'Heebo', sans-serif" }}
                  >
                    <Share2 size={18} className="text-[#03ffe6]" />
                    <span>{isHe ? 'שיתוף' : 'Share'}</span>
                  </button>
                )}
              </div>
              {letterCopied === 'fail' && (
                <p className="text-sm text-center text-[#b45309]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                  {isHe ? 'לא הצלחתי להעתיק. אפשר לסמן את הטקסט באצבע ולהעתיק.' : 'Could not copy — select the text and copy it.'}
                </p>
              )}
            </div>
          </div>
        ) : isLastStage ? (
          <div className="flex flex-col items-center gap-3 pt-4">
            {extraAction && (
              <button
                type="button"
                onClick={extraAction.onClick}
                className="w-[280px] h-[53px] rounded-xl border-2 border-[#9747ff] text-[#9747ff] text-base
                           hover:bg-[rgba(151,71,255,0.06)] transition-colors flex items-center justify-center gap-2"
                style={{ fontFamily: "'Heebo', sans-serif" }}
              >
                <Heart size={18} />
                <span>{extraAction.label}</span>
              </button>
            )}
            <button
              type="button"
              disabled={loadingGift}
              onClick={async () => {
                setLoadingGift(true);
                setGiftError(false);
                try {
                  const result = await fetchDeepAnalysis(getToken, conversationId);
                  setDeepView(result);
                } catch {
                  setGiftError(true);
                } finally {
                  setLoadingGift(false);
                }
              }}
              className="w-[280px] h-[53px] rounded-xl bg-[#9747ff] text-white text-base
                         hover:bg-[#8035e6] transition-colors
                         drop-shadow-[0px_8px_2.9px_rgba(0,0,0,0.12)]
                         flex items-center justify-center gap-2 disabled:opacity-50"
              style={{ fontFamily: "'Heebo', sans-serif" }}
            >
              {loadingGift ? (
                <div className="h-5 w-5 animate-spin rounded-full border-2 border-white border-t-transparent" />
              ) : (
                <>
                  <Gift size={18} />
                  <span>{isHe ? (fem ? 'קבלי את המתנה מבני' : 'קבל את המתנה מבני') : 'Receive Beni\'s gift'}</span>
                </>
              )}
            </button>
            {giftError && (
              <p className="text-sm text-red-500" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {isHe ? (fem ? 'משהו השתבש, נסי שוב' : 'משהו השתבש, נסה שוב') : 'Something went wrong, try again'}
              </p>
            )}
            <div className="flex items-center gap-2">
              <p className="text-sm text-[#2d4658] opacity-60" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {isHe ? 'מכתב אישי מבני — המבט שלו עליך' : 'A personal letter from Beni — how he sees you'}
              </p>
              <Heart size={14} className="text-[#e57373] opacity-60" />
            </div>
          </div>
        ) : (
          <>
            <div className="flex items-center justify-center gap-2 pt-2">
              <p className="text-sm text-[#2d4658] opacity-60" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {isHe ? 'בסוף המסע מחכה לך מתנה ממני — בני' : 'A gift from me awaits you at the end — Beni'}
              </p>
              <Heart size={14} className="text-[#e57373] opacity-60" />
            </div>

            {/* CTA button */}
            <div className="flex flex-col items-center gap-2 pt-4">
              <button
                type="button"
                onClick={() => onContinue(personalStatement || undefined)}
                className="w-[239px] h-[53px] rounded-xl bg-[#9747ff] text-white text-base
                           hover:bg-[#8035e6] transition-colors
                           drop-shadow-[0px_8px_2.9px_rgba(0,0,0,0.12)]
                           flex items-center justify-center gap-2"
                style={{ fontFamily: "'Heebo', sans-serif" }}
              >
                <span>{continueLabel ?? (isHe ? 'המשך לצעד הבא' : 'Continue to next step')}</span>
              </button>

              <p className="text-base text-[#2d4658]" style={{ fontFamily: "'Heebo', sans-serif" }}>
                {nextStepText ?? (isHe
                  ? `הצעד הבא שלך - ${summary.next_stage_title}`
                  : `Your next step — ${summary.next_stage_title}`)}
              </p>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
