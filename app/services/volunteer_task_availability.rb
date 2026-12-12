# Read-only claim offers for the tour and task detail page. The claim itself
# rechecks eligibility on the current task, including linked ticket rules.
class VolunteerTaskAvailability
  class << self
    def for_tool(tool, member)
      return [] if tool.disabled? || !tool.shop || tool.shop.disabled?
      return [] if member && !member.fully_active_unexpired?

      tasks = available_parents.where(shop_id: tool.shop_id, :affected_tool_ids.in => [tool.id.to_s])
        .order_by(task_number: :asc).to_a
      return tasks.select { |task| eligible?(task, member) } if member

      ticket_ids = tasks.filter_map(&:ticket_id)
      return tasks if ticket_ids.empty?

      active = FixTicket.in(id: ticket_ids, status: FixTicket::ACTIVE).pluck(:id).to_set
      tasks.select { |task| !task.ticket_id || active.include?(task.ticket_id) }
    end

    def claimable_by?(task, member)
      !!(member&.fully_active_unexpired? && available_parents.where(id: task.id).exists? && eligible?(task, member))
    end

    private

    def available_parents
      VolunteerTask.claimable.where(parent_task_id: nil)
    end

    def eligible?(task, member)
      task.eligible_for?(member) && !task.reusable_claimed_by?(member)
    end
  end
end
