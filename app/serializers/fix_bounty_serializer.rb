class FixBountySerializer < VolunteerTaskSerializer
  attribute :capabilities do
    {
      canClaim: VolunteerTaskAvailability.claimable_by?(object, scope),
      canSubmitCompletion: !!(scope && object.status == 'claimed' && object.claimed_by_id == scope.id)
    }
  end
end
