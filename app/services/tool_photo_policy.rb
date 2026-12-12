class ToolPhotoPolicy
  def initialize(member, approver:)
    @member = member
    @approver = approver
  end

  def manage?(tool)
    !!(@member && (@member.role.in?(%w[admin board_member]) || @member.manages_shop?(tool.shop_id)))
  end

  def upload?(tool)
    manage?(tool) || !!(@member && !tool.disabled? && @member.valid_for_checkout_request? &&
      @approver&.can_approve_tool?(tool))
  end

  def view?(tool)
    return false unless @member && tool&.shop
    return true if manage?(tool)
    return false if tool.shop.disabled?

    !tool.disabled? || ToolCheckout.valid_at.where(member_id: @member.id, tool_id: tool.id).exists?
  end
end
