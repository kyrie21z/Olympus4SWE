import argusAvatar from "../assets/council/argus.png";
import captainAvatar from "../assets/council/captain.png";
import criticAvatar from "../assets/council/critic.png";
import hephaestusAvatar from "../assets/council/hephaestus.png";
import hermesAvatar from "../assets/council/hermes.png";
import logicianAvatar from "../assets/council/logician.png";
import researcherAvatar from "../assets/council/researcher.png";
import zeusAvatar from "../assets/council/zeus.png";
import { resolveOlympianMedallionKey, type OlympianMedallionKey } from "../lib/collaborationRoles";

const MEDALLION_ASSETS: Record<OlympianMedallionKey, string> = {
  zeus: zeusAvatar,
  council: captainAvatar,
  captain: captainAvatar,
  researcher: researcherAvatar,
  logician: logicianAvatar,
  critic: criticAvatar,
  hermes: hermesAvatar,
  hephaestus: hephaestusAvatar,
  argus: argusAvatar,
};

/** Unified B1 mineral-ink neoclassical copperplate medallion avatar. */
export function Olympian({ name }: { name: string }) {
  const role = resolveOlympianMedallionKey(name);
  return (
    <span className="olympian" data-role={role} aria-hidden="true">
      <img
        className="olympian-medallion"
        src={MEDALLION_ASSETS[role]}
        alt=""
        draggable={false}
      />
    </span>
  );
}
