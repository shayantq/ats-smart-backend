import { useEffect, useRef } from "react";
import { Track, type Participant, type Room } from "livekit-client";

function TrackView({ track, label, local = false }: { track: Track; label: string; local?: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = track.attach();
    if (element instanceof HTMLVideoElement) {
      element.playsInline = true;
      element.className = "absolute inset-0 h-full w-full object-contain";
    }
    if (local) element.muted = true;
    element.setAttribute("aria-label", label);
    host.current?.appendChild(element);
    return () => {
      track.detach(element);
      element.remove();
    };
  }, [track, label, local]);
  return <div ref={host} className="contents" />;
}

function participantLabel(person: Participant, ownRole?: string) {
  const role = ownRole ?? person.identity.split("-")[0];
  const title = role === "candidate" ? "کارجو" : role === "interviewer" ? "مصاحبه‌کننده" : "شرکت‌کننده";
  return (person.name ? person.name + " · " : "") + title + (ownRole ? " (شما)" : "");
}

function liveTrack(person: Participant, source: Track.Source) {
  const publication = person.getTrackPublication(source);
  return publication && !publication.isMuted ? publication.track : undefined;
}

function ParticipantTile({ person, ownRole }: { person: Participant; ownRole?: string }) {
  const label = participantLabel(person, ownRole);
  const video = liveTrack(person, Track.Source.Camera);
  const audio = liveTrack(person, Track.Source.Microphone);
  return <article aria-label={label} className="relative grid aspect-video min-h-[11rem] w-full min-w-0 grid-cols-1 grid-rows-[1fr_auto] overflow-hidden rounded-2xl bg-slate-900 text-white dark:bg-slate-950">
    {video ? <TrackView track={video} local={!!ownRole} label={"تصویر " + label} /> :
      <div className="grid content-center justify-items-center gap-1 px-2 text-center text-caption text-slate-200">
        <svg aria-hidden="true" className={ownRole ? "h-9 w-9" : "h-10 w-10 lg:h-16 lg:w-16"} viewBox="0 0 48 48" fill="none">
          <circle cx="24" cy="24" r="24" fill="#334155" />
          <circle cx="24" cy="18" r="7" stroke="currentColor" strokeWidth="2" />
          <path d="M11 37c2-12 24-12 26 0" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
        دوربین خاموش یا در دسترس نیست
      </div>}
    <div className="relative row-start-2 flex flex-wrap items-center justify-between gap-1 bg-black/70 px-3 py-2 text-caption">
      <bdi className="max-w-full truncate">{label}</bdi>
      <span className="inline-flex items-center gap-1">
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
          <rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10a7 7 0 0 0 14 0M12 17v5" />
          {!audio && <path d="M2 2l20 20" />}
        </svg>
        {audio ? "صدا فعال" : "صدا قطع یا در دسترس نیست"}
      </span>
    </div>
  </article>;
}

export default function InterviewStage({ room, role }: { room: Room; role: "candidate" | "interviewer" }) {
  const others = Array.from(room.remoteParticipants.values());
  const local = room.localParticipant;
  const presentations = [...others, local].flatMap(person => {
    const track = liveTrack(person, Track.Source.ScreenShare);
    if (!track) return [];
    const label = "صفحهٔ " + participantLabel(person, person === local ? role : undefined);
    return [<article key={person.identity} aria-label={label} className="relative aspect-video min-w-0 overflow-hidden rounded-2xl bg-slate-950">
      <TrackView track={track} label={label} local={person === local} />
      <p className="absolute bottom-2 right-2 rounded-lg bg-black/70 px-3 py-1 text-sm text-white">{label}</p>
    </article>];
  });
  return <section aria-label="تصویر و صدای شرکت‌کنندگان" className="grid min-w-0 grid-cols-1 items-start gap-3 md:grid-cols-[minmax(0,1fr)_minmax(15rem,26%)]">
    {others.map(person => {
      const audio = liveTrack(person, Track.Source.Microphone);
      return audio && <TrackView key={person.identity} track={audio} label={"صدای " + participantLabel(person)} />;
    })}
    <div className="grid min-w-0 grid-cols-1 gap-3">
      {presentations}
      {!presentations.length && others.map(person => <ParticipantTile key={person.identity} person={person} />)}
      {!others.length && !presentations.length && <p role="status" className="grid aspect-video place-items-center rounded-2xl bg-slate-900 p-4 text-center text-white">
        در انتظار ورود {role === "candidate" ? "مصاحبه‌کننده" : "کارجو"}…
      </p>}
    </div>
    <div className="grid min-w-0 grid-cols-1 gap-3">
      {!!presentations.length && others.map(person => <ParticipantTile key={person.identity} person={person} />)}
      <div className="w-full max-w-[18rem] justify-self-end md:max-w-none">
        <ParticipantTile person={local} ownRole={role} />
      </div>
    </div>
  </section>;
}
