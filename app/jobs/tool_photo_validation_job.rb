class ToolPhotoValidationJob < ApplicationJob
  # Move the cursor after each attempt, so failures cannot starve later tools.
  def perform
    Tool.where('photo_alerts.0' => { '$exists' => true }).each do |tool|
      tool.photo_alerts.each { |id| ToolPhotos.new(tool).alert(id) }
    end
    key = 'tool_photo_validation_cursor'
    cursor = REDIS.get(key)
    tools = Tool.where('photos.0' => { '$exists' => true }).order_by(id: :asc)
    tools = tools.where(:id.gt => BSON::ObjectId.from_string(cursor)) if cursor.present?
    checked = 0
    tools.limit(100).each do |tool|
      gallery = ToolPhotos.new(tool)
      tool.photos.each do |photo|
        ToolPhotoFile.verify(gallery.file_id(photo))
      rescue ToolPhotoFile::Missing
        gallery.remove(photo, invalid: true)
      rescue ToolPhotoFile::Unavailable
        Rails.logger.warn("[ToolPhoto] validation deferred for #{tool.id}")
        REDIS.set(key, tool.id.to_s)
        return
      end
      REDIS.set(key, tool.id.to_s)
      checked += 1
    end
    REDIS.del(key) if checked < 100
  end
end
