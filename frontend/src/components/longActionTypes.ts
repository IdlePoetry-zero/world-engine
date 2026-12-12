import { type Ref } from 'react'
import {
  type CharacterEntity, type ItineraryRouteOption, type JobStatusRecord, type LongActionRequest, type MarketOfferQuote,
  type OwnActiveTravel, type OwnStudySkill, type OwnWorkAssignment, type Settings, type TravelOption,
  type WorldAdvanceRequest,
} from '../api/client'
import { type Notice } from '../App'

export type Activity = LongActionRequest['activity']
export type CommitmentConflictPreference = 'remind' | 'allow_miss'
export type TravelPlanMode = 'single' | 'itinerary'
export type TravelDraftControls = { prepareRoute: (routeId: string) => boolean }
export type ProgressRequest = { kind: 'long_action'; body: LongActionRequest } | { kind: 'world_advance'; body: WorldAdvanceRequest }

export type LongActionProps = {
  worldId: string
  branchId: string | null
  currentTick: string
  stateVersion: string
  daySeconds?: number
  yearDays?: number
  travelOptions?: TravelOption[] | null
  travelDraftControls?: Ref<TravelDraftControls>
  itineraryRouteOptions?: ItineraryRouteOption[] | null
  ownActiveTravel?: OwnActiveTravel | null
  visibleContacts?: CharacterEntity[] | null
  currentPlaceId?: string | null
  ownStudySkills?: OwnStudySkill[] | null
  ownWorkAssignments?: OwnWorkAssignment[] | null
  marketOffers?: MarketOfferQuote[] | null
  marketCurrency?: string | null
  actorId?: string | null
  chatLongActionJob?: { jobId: string; worldId: string; branchId: string; actorId: string } | null
  onChatJobStatus?: (job: JobStatusRecord) => void
  profile: Pick<Settings, 'speed' | 'depth'> | null
  profileLoading: boolean
  profileError: string | null
  disabled: boolean
  onRefresh: () => void
  onNotice: (notice: Notice) => void
}
