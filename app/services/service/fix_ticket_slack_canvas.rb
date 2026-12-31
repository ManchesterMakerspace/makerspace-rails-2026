module Service
  # A single bot-managed tab for the configured workspace and ticket channel.
  # No reporter or discussion data is loaded when rendering a ticket.
  class FixTicketSlackCanvas
    TITLE = 'Open Tickets'
    MAX_CONTENT_BYTES = 1.megabyte
    FIELDS = %i[id title shop_id tool_id uncatalogued_tool status created_at updated_at category description].freeze
    FOOTER = '_Open, in progress and waiting for parts. Dates are Eastern time._'

    def self.rebuild! = sync!

    def self.sync!(ticket_id = nil)
      return unless SlackConnector.message_destination_mode == 'production'
      return if SystemConfig.slack_tickets_channel.blank?

      # Re-read settings and ticket state inside the same renewable lease for
      # incremental updates and full rebuilds. Queued jobs may run out of order.
      FixTicketDeliveryLease.with('open-tickets-canvas') do
        configured = SystemConfig.slack_tickets_channel
        next if configured.blank?
        channel = SlackConnector.resolved_channel_id(configured)
        rm = SlackConnector.resolved_channel_id(SlackConnector.resource_managers_channel)
        next if SlackChannelCache.normalize_name(channel) == SlackChannelCache.normalize_name(rm)
        unless [channel, rm].all? { |id| SlackChannelCache.channel_id?(id) }
          raise 'Cannot verify distinct Fix Tickets and RM channel IDs'
        end
        team = SlackConnector.team_id
        raise 'Cannot verify the Slack workspace for Open Tickets' if team.blank?

        new(team, channel).publish!(ticket_id)
      end
    end

    def initialize(team, channel)
      @channel = channel
      @record = SystemConfig.find_or_initialize_by(key: "fix_ticket_canvas/#{team}/#{channel}")
      @canvas_id = @record.value.presence
    end

    def publish!(ticket_id)
      return create! unless @canvas_id

      begin
        if ticket_id && @record.last_run_status == 'success'
          edit!(FixTicketId.mongoize(ticket_id))
        else
          replace!
        end
      rescue Slack::Web::Api::Errors::CanvasNotFound, Slack::Web::Api::Errors::CanvasDeleted
        create!
      end
    end

    private

    def check_lease!
      Thread.current[:fix_delivery_lease]&.call
    end

    def create!
      check_lease!
      @canvas_id = SlackConnector.create_canvas(TITLE, channel_id: @channel)
      raise 'Slack did not return an Open Tickets canvas ID' if @canvas_id.blank?

      # Save the allocation before the access or content calls. A retry can
      # finish populating this same tab if either request fails.
      @record.update!(value: @canvas_id, last_run_status: 'pending')
      replace!
    end

    def replace!
      check_lease!
      @record.update!(last_run_status: 'pending') unless @record.last_run_status == 'pending'
      SlackConnector.set_canvas_channel_access(@canvas_id, @channel)
      first = true
      each_document do |document|
        check_lease!
        if first
          SlackConnector.replace_canvas(@canvas_id, document)
          first = false
        else
          change!('insert_at_end', markdown: document)
        end
      end
      @record.update!(last_run_status: 'success', last_run_at: Time.current)
    end

    def edit!(id)
      ticket = FixTicket.only(*FIELDS).where(id: id).first
      check_lease!
      sections = SlackConnector.lookup_canvas_sections(@canvas_id, contains_text: marker(id))
      return replace! unless sections.is_a?(Array) && sections.size <= 1

      section_id = section_identifier(sections.first)
      return replace! if sections.size == 1 && section_id.blank?

      if ticket&.active?
        markdown = entries([ticket]).first
        change!(section_id ? 'replace' : 'insert_at_start', section_id: section_id, markdown: markdown)
      elsif section_id
        change!('delete', section_id: section_id)
      end
    rescue Slack::Web::Api::Errors::CanvasEditingFailed
      replace!
    end

    def section_identifier(section)
      return section.section_id if section.respond_to?(:section_id)
      return section.id if section.respond_to?(:id)
      return unless section.is_a?(Hash)

      section['section_id'] || section[:section_id] || section['id'] || section[:id]
    end

    # canvases.edit accepts one operation per request. Never send a replace
    # without a section ID here, as that would erase the other tickets.
    def change!(operation, section_id: nil, markdown: nil)
      change = { operation: operation }
      change[:section_id] = section_id if section_id
      change[:document_content] = { type: 'markdown', markdown: markdown } if markdown
      check_lease!
      SlackConnector.edit_canvas(@canvas_id, [change])
    end

    # Keep each two-line paragraph intact across Slack's 1 MiB content limit.
    def each_document
      document = +''
      FixTicket.where(:status.in => FixTicket::ACTIVE).only(*FIELDS)
        .order_by(created_at: :desc, _id: :desc).each_slice(100) do |batch|
        entries(batch).each do |entry|
          if document.bytesize + entry.bytesize + 2 + FOOTER.bytesize > MAX_CONTENT_BYTES
            yield document
            document = +''
          end
          document << entry << "\n\n"
        end
      end
      yield document << FOOTER
    end

    def entries(tickets)
      shops = Shop.where(:id.in => tickets.filter_map(&:shop_id).uniq).pluck(:id, :name).to_h
      tools = Tool.where(:id.in => tickets.filter_map(&:tool_id).uniq).pluck(:id, :name).to_h
      tickets.map do |ticket|
        shop = shops[ticket.shop_id] || 'No shop'
        tool = tools[ticket.tool_id] || ticket.uncatalogued_tool.presence || 'No tool'
        title = "[#{plain(ticket.title)}](#{FixTicketDelivery.url(ticket)})"
        first = ["**#{marker(ticket.id)}** #{title}", "Shop · #{plain(shop)}", "Tool · #{plain(tool)}",
          ticket.status.humanize, "Created #{date(ticket.created_at)}", "Updated #{date(ticket.updated_at)}"]
        # Two trailing spaces make a hard line break within the same section.
        "#{first.join('  |  ')}  \n**#{ticket.category.humanize}** — #{plain(ticket.description)}"
      end
    end

    # Include a delimiter so a text lookup for ticket 1 never matches 10.
    def marker(id) = "Ticket ##{id} —"
    def date(value) = value&.in_time_zone(ReservationService::ZONE)&.strftime('%Y-%m-%d %H:%M %Z') || 'unknown'

    def plain(value)
      value.to_s.squish.tr('<>@', '＜＞＠').gsub(/Ticket #(?=[0-9a-f]+ —)/i, 'Ticket №')
        .gsub(/([\\`*_{}\[\]()#!|~])/) { |char| "\\#{char}" }
    end
  end
end
