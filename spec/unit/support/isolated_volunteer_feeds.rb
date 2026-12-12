require 'redis'
require_relative '../../../app/models/concerns/volunteer_feed_source'
require_relative '../../../app/services/volunteer_feed_cache'

RSpec.shared_context 'with isolated volunteer feed writes' do
  before do
    # These model specs use in-memory collections. Keep their write callbacks
    # and isolate the Redis publication covered by the request specs.
    allow(VolunteerFeedCache).to receive(:batch).and_yield
    allow(VolunteerFeedCache).to receive(:changing).and_yield
  end
end
