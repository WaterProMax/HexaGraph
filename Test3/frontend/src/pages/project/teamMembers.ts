import type { BotInstance, ProjectMembership } from "../../api/types";
import type { TeamMember } from "./TeamStrip";

/**
 * Shared team directory for the project main path and the `/workstation` graph.
 *
 * Both pages must resolve the same acting identity and the same member list, so
 * the "who can dispatch" rule lives in one place instead of two copies.
 */

/** Acting identity for dispatch/discussion reads: the leader, else the first member. */
export function defaultActor(members: TeamMember[]): string {
  return members.find((member) => member.is_leader)?.bot_id || members[0]?.bot_id || "";
}

/**
 * Join project memberships with the bot directory.
 *
 * A membership whose bot no longer exists is dropped, so the dispatch select
 * can never send an id the backend would reject as `assignee_not_member`.
 */
export function buildTeamMembers(
  membershipRes: { items?: ProjectMembership[] } | null | undefined,
  botRes: { items?: BotInstance[] } | null | undefined,
): TeamMember[] {
  const bots: BotInstance[] = Array.isArray(botRes?.items) ? (botRes as { items: BotInstance[] }).items : [];
  const botMap = new Map(bots.map((bot) => [bot.bot_id, bot]));
  const memberships = Array.isArray(membershipRes?.items)
    ? (membershipRes as { items: ProjectMembership[] }).items
    : [];
  return memberships.flatMap((member) => {
    const bot = botMap.get(member.bot_id);
    if (!bot) return [];
    return [
      {
        bot_id: member.bot_id,
        display_name: bot.display_name,
        role_template: bot.role_template,
        status: bot.status,
        role_in_project: member.role_in_project,
        is_leader: Boolean(member.is_leader),
      },
    ];
  });
}