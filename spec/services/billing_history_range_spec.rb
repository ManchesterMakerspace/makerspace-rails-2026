require 'rails_helper'

RSpec.describe BillingHistoryRange do
  it 'leaves a general query unbounded' do
    expect(described_class.bounds({}, member_scoped: false)).to eq(start_date: nil, end_date: nil)
  end

  it 'accepts both the old HTTP dates and precise ISO timestamps' do
    filters = { start_date: 'Sun, 10 Mar 2024 05:00:00 GMT', end_date: '2024-03-11T03:59:59.999Z' }
    expect(described_class.bounds(filters, member_scoped: true)).to eq(
      start_date: Time.utc(2024, 3, 10, 5), end_date: Time.utc(2024, 3, 11, 3, 59, 59, 999000))
  end
end
