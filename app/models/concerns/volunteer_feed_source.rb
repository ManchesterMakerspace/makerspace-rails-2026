module VolunteerFeedSource
  extend ActiveSupport::Concern

  class_methods do
    def updates_volunteer_feed(feed, *fields, &eligible)
      class_attribute :volunteer_feed, :volunteer_fields, :volunteer_condition, instance_writer: false
      self.volunteer_feed = feed
      self.volunteer_fields = fields
      self.volunteer_condition = eligible
      around_save :with_volunteer_feed_change, prepend: true, if: -> {
        (new_record? || (changed & volunteer_fields).any?) && feed_source?
      }
      around_destroy :with_volunteer_feed_change, prepend: true, if: :feed_source?
    end
  end

  # Mongoid atomic sets bypass save callbacks (including recurring cooldowns).
  def set(fields)
    return super unless (fields.keys.map(&:to_s) & volunteer_fields).any? && feed_source?
    with_volunteer_feed_change { super }
  end

  private

  def feed_source? = !volunteer_condition || instance_exec(&volunteer_condition)

  def with_volunteer_feed_change(&write)
    VolunteerFeedCache.changing(volunteer_feed, &write)
  end
end
