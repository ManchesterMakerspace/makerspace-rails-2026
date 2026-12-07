class VolunteerTaskReviewsController < AuthenticationController
  def index
    tasks = VolunteerTask.where(status: 'pending', :claimed_by_id.ne => current_member.id).order_by(completed_at: :asc)
    unless VolunteerAdministrationAuthorization::GLOBAL_ROLES.include?(current_member.role)
      shops = current_member.role == 'resource_manager' ? current_member.resource_manager_shop_ids : []
      tool_ids = current_member.valid_for_checkout_request? ? CheckoutApprover.allowed_tool_ids_for_member(current_member.id) : []
      tasks = tasks.any_of({ :shop_id.in => shops }, { :prerequisite_tool_ids.in => tool_ids })
    end
    tasks = tasks.where(id: params[:task_id]) if params[:task_id].present?
    reviews = tasks.filter_map do |task|
      next unless VolunteerClaimReview.authorized?(current_member, task)
      visibility = VolunteerTaskVisibility.new(task, current_member)
      { id: task.id.to_s, number: task.task_number, title: task.title, description: task.description,
        shop: visibility.shop&.name, tools: visibility.prerequisite_tools.map(&:name), credits: task.credit_value,
        claimant: task.claimed_by&.fullname, claimedAt: task.claimed_at, submittedAt: task.completed_at,
        claimToken: VolunteerClaimReview.token(task) }
    end
    render json: reviews, adapter: :attributes
  end

  def decision
    task = VolunteerTask.find(params[:id])
    raise Mongoid::Errors::DocumentNotFound.new(VolunteerTask, { id: params[:id] }) unless task
    raise Error::Forbidden.new unless task.status == 'pending' && current_member.id != task.claimed_by_id
    VolunteerClaimReview.decide!(task, current_member, params.require(:decision), reason: params[:reason],
      expected: params.require(:claim_token))
    head :no_content
  end
end
