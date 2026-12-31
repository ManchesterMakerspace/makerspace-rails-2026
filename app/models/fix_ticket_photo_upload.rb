# Short-lived normalized portal images. Only the owning member can claim a
# selection, inside the transaction that creates its ticket event.
class FixTicketPhotoUpload
  include Mongoid::Document

  field :_id, type: String
  field :actor_id, type: BSON::ObjectId
  field :photo_id, type: String
  field :bytes, type: BSON::Binary
  field :claimed, type: Boolean, default: false
  field :expires_at, type: Time
  index({ expires_at: 1 }, expire_after_seconds: 0)
  index({ actor_id: 1, photo_id: 1 })

  def self.stage!(member, upload_id, encoded)
    policy = FixTicketPolicy.new(member)
    unless policy.current? || policy.global? || policy.scope.any? { |ticket| FixTicketPolicy.new(member, ticket).note? }
      raise Error::Forbidden.new
    end
    raise ToolPhotoFile::Invalid, :selection unless upload_id.is_a?(String) && upload_id.match?(/\A[a-zA-Z0-9_-]{12,100}\z/)
    key = Digest::SHA256.hexdigest("#{member.id}/#{upload_id}")
    existing = where(id: key).only(:photo_id).first
    return existing.photo_id if existing

    store!(member, key, ToolPhotoFile.normalize(encoded))
  end

  def self.store!(member, key, jpeg)
    selection = { actor_id: member.id, photo_id: SecureRandom.uuid, bytes: BSON::Binary.new(jpeg),
      expires_at: 1.hour.from_now, claimed: false }
    collection.find_one_and_update({ _id: key }, { '$setOnInsert' => selection },
      upsert: true, return_document: :after, projection: { photo_id: 1 }).fetch('photo_id')
  end

  def self.claim!(actor, photo_id)
    result = collection.find_one_and_update(
      { actor_id: actor.id, photo_id: photo_id, claimed: false, expires_at: { '$gt' => Time.current } },
      { '$set' => { claimed: true, expires_at: 24.hours.from_now } },
      projection: { _id: 1 }, session: Mongoid::Threaded.get_session)
    raise FixTicketPhotoFailure::SelectionUnavailable.new(FixTicketPhotoFailure::SELECTION) unless result
  end
end
