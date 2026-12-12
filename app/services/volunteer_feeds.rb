require 'cgi'

class VolunteerFeeds
  BOARD_LIMIT = 10
  TASK_FIELDS = %w[task_number title description credit_value status claimed_at next_available day_of_week].freeze
  CARD_FIELDS = %w[task_number title description credit_value shop_name prerequisite_tools].freeze

  class << self
    def leaderboard
      top = [(SystemConfig.get('volunteer_leaderboard_top') || 10).to_i, 0].max
      pipeline = [
        { '$match' => { status: { '$in' => %w[approved reversal] } } },
        { '$group' => { _id: '$member_id', total: { '$sum' => '$credit_value' } } },
        { '$sort' => { total: -1, _id: 1 } },
        { '$lookup' => { from: 'members', localField: '_id', foreignField: '_id', as: 'member' } },
        { '$unwind' => '$member' }, { '$match' => { 'member.merged_at' => nil } },
        { '$limit' => [top, BOARD_LIMIT].max },
        { '$project' => { total: 1, first: '$member.firstname', last: '$member.lastname' } }
      ]
      rows = VolunteerCredit.collection.aggregate(pipeline).to_a
      public_rows = rows.first(top).map.with_index(1) do |row, rank|
        { 'rank' => rank, 'name' => "#{row['first']} #{row['last']}", 'lifetime_credits' => row['total'].to_f.round(1) }
      end
      kiosk_rows = rows.first(BOARD_LIMIT).map.with_index(1) do |row, rank|
        first = row['first'].to_s.strip.presence || 'Member'
        initial = row['last'].to_s.strip.first
        { 'rank' => rank, 'name' => [first, ("#{initial}." if initial.present?)].compact.join(' '),
          'lifetime_credits' => row['total'].to_f }
      end
      { 'public' => public_rows, 'kiosk' => kiosk_rows }
    end

    def public_tasks(tasks)
      tool_ids = tasks.flat_map(&:prerequisite_tool_ids).compact.uniq
      tools = Tool.in(id: tool_ids).only(:name, :shop_id, :disabled).to_a
      shop_ids = (tasks.map(&:shop_id) | tools.map(&:shop_id)).compact
      shops = Shop.in(id: shop_ids).only(:name, :disabled).index_by(&:id)
      policy = FixTicketPolicy.new(nil)
      visible_tools = tools.select { |tool| policy.catalog_tool_visible?(tool, shops[tool.shop_id]) }.index_by { |tool| tool.id.to_s }
      tasks.map do |task|
        shop = shops[task.shop_id]
        TASK_FIELDS.index_with { |field| task.public_send(field) }.merge(
          'id' => task.id.to_s, 'shop_name' => (shop.name if policy.catalog_shop_visible?(shop)),
          'prerequisite_tools' => Array(task.prerequisite_tool_ids).map(&:to_s).uniq.filter_map { |id| visible_tools[id]&.name })
      end
    end

    def bounties(date)
      tasks = VolunteerTask.claimable(date).where(parent_task_id: nil).order_by(task_number: :asc, id: :asc).to_a
      rows = public_tasks(tasks)
      ticket_ids = tasks.filter_map(&:ticket_id).uniq
      active = FixTicket.in(id: ticket_ids, status: FixTicket::ACTIVE).pluck(:id).to_set
      cards = []
      candidates = []
      tasks.zip(rows).each do |task, row|
        next if task.ticket_id && !active.include?(task.ticket_id)
        cards << row.slice(*CARD_FIELDS)
        candidates << candidate(task, row['shop_name'], 'task', task.status != 'available' && !task.day_of_week.nil?)
      end
      events = VolunteerEvent.where(status: 'open').any_of({ event_date: nil }, { :event_date.gte => date })
        .only(:title, :credit_value, :shop_id).to_a
      event_shops = Shop.in(id: events.filter_map(&:shop_id).uniq).where(:disabled.ne => true).pluck(:id, :name).to_h
      events.each { |event| candidates << candidate(event, event_shops[event.shop_id], 'event', false) }
      candidates.sort_by! { |row| [-row['credit_value'], row['title'].downcase(:fold), row['id'], row['kind']] }
      cards.sort_by! { |row| [row['task_number'].nil? ? 1 : 0, row['task_number'].to_i] }
      { 'public' => rows, 'kiosk' => { 'tasks' => cards, 'opportunities' => ranked(candidates) }, 'candidates' => candidates }
    end

    def bounty_view(data, kiosk:, shop:)
      needle = CGI.unescape(shop.to_s).strip.downcase
      return data.fetch(kiosk ? 'kiosk' : 'public') if needle.empty?
      matches = ->(row) { row['shop_name'].to_s.downcase.include?(needle) }
      return data.fetch('public').select(&matches) unless kiosk
      { 'tasks' => data.fetch('kiosk').fetch('tasks').select(&matches),
        'opportunities' => ranked(data.fetch('candidates').select(&matches)) }
    end

    private

    def candidate(record, shop, kind, priority)
      { 'id' => record.id.to_s, 'title' => record.title, 'credit_value' => record.credit_value,
        'shop_name' => shop, 'kind' => kind, 'priority' => priority }
    end

    def ranked(rows)
      promoted = rows.select { |row| row['priority'] }.first(3)
      (promoted + (rows - promoted)).first(BOARD_LIMIT).map { |row| row.slice('title', 'credit_value') }
    end
  end
end
