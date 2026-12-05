class GoogleEvent
  include Mongoid::Document
  include Mongoid::Timestamps
  store_in collection: 'google_events'

  %i[calendar_id google_event_id name summary venue_label timezone public_url status visibility
     series_id original_start date_start date_end etag portal_state privacy_error].each do |key|
    field key, type: String
  end
  %i[starts_at ends_at synced_at].each { |key| field key, type: Time }
  field :eventbrite_event_id, type: BSON::ObjectId
  field :creator_id, type: BSON::ObjectId
  field :shop_id, type: BSON::ObjectId
  field :removed, type: Boolean, default: false
  field :privacy_pending, type: Boolean, default: false
  validates :calendar_id, :google_event_id, presence: true
  index({ calendar_id: 1, google_event_id: 1 }, unique: true)
  index({ calendar_id: 1, starts_at: 1, ends_at: 1 })
  index({ eventbrite_event_id: 1 })
  index({ portal_state: 1, created_at: 1 })

  def self.calendar_id = ENV['GOOGLE_EVENTS_CALENDAR_ID'].presence
  def self.current = where(calendar_id: calendar_id, removed: false)
  def self.visible = current.where(:portal_state.in => [nil, 'published'], :status.ne => 'cancelled')
  def self.public_occurrences
    visible.where(eventbrite_event_id: nil, privacy_pending: false, status: 'confirmed',
      :visibility.in => %w[default public], :venue_label.not => EventsCalendar::SilentReminders::LABEL)
  end
  def draft? = %w[creating draft publishing cancelling].include?(portal_state)
  def editable_by?(actor) = creator_id.present? && (actor.id == creator_id || actor.role == 'admin')
  def announceable?
    !removed && !draft? && !privacy_pending && !eventbrite_event_id && !EventsCalendar::SilentReminders::LABEL.match?(venue_label) &&
      status == 'confirmed' && %w[default public].include?(visibility)
  end
end
