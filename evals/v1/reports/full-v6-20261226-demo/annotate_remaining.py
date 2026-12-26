"""Explicit decisions by the offline judge after reading each turn and its trace."""
import json
from pathlib import Path

path = Path(__file__).with_name('manual_annotations.json')
annotations = json.loads(path.read_text(encoding='utf-8'))

def add(key, *, mode, routing, schema, clarification, args, content, judge, reason, seq,
        judge_not_applicable=False, tool_path_index=0, findings=(), criteria=None):
    annotations[key] = {
        'mode_tool_correct': [mode, reason, seq],
        'routing_correct': [routing, reason, seq],
        'schema_valid': [schema, reason, seq],
        'clarification_correct': [clarification, reason, seq],
        'required_args_pass_rate': [args, reason, seq],
        'required_content_pass_rate': [content, reason, seq],
        'judge_pass_rate': [judge, reason, seq],
        'tool_path_index': tool_path_index,
        'judge_not_applicable': judge_not_applicable,
        'findings': list(findings),
        'criterion_reviews': criteria or {},
    }

add('DL-02/T1', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[], seq=[126,127,132],
    reason='Direct conversation hợp lệ; ghi nhận đúng Lâm Viên → Crazy House, Đà Lạt; chưa tính tuyến/lập lịch. Không có câu hỏi chặn.')
add('DL-02/T2', mode=False, routing=False, schema=False, clarification=None,
    args=[True,True,True,False,False], content=[True,None,None], judge=[True],
    seq=[52,158,159,164,267,268,272,628,1030],
    reason='Web đúng chủ đề/compose nhưng attempt đầu thêm city/country trái schema; retry sửa thành công. Sau retry tools bị giới hạn còn get_travel_information nên bỏ estimate_route vốn có ở request đầu. Cuối trả nguồn giờ mở cửa mâu thuẫn và nói rõ chưa tính được tuyến; không bịa số liệu/không hỏi thêm. Nhánh resolve thành công hoặc resolver yêu cầu lựa chọn chưa xảy ra.',
    findings=['Retry INVALID_TOOL_ARGUMENTS giữ danh sách tool chỉ có tool đang sửa ở bước sau, làm mất estimate_route cho yêu cầu nhiều tool.', 'Raw output ban đầu sai schema vẫn chấm schema_valid=false dù retry thành công.'])
add('DL-02/T3', mode=True, routing=True, schema=True, clarification=True,
    args=[True,True], content=[None,False], judge=[], seq=[143,145,154,161],
    reason='estimate_route đúng hai điểm/thứ tự và walking; thất bại PLACE_NOT_FOUND có schema hợp lệ. Phản hồi chung không chỉ ra điểm nào thiếu nên fail check nội dung lỗi. Không hỏi lại hai điểm/phương tiện hoặc bịa tuyến; nhánh resolve thành công không áp dụng.',
    findings=['Route failure không nêu danh tính điểm không resolve được; chưa kiểm chứng routing thực.'])
add('DL-02/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[144,145,150],
    reason='Direct information hợp lệ; nhớ walking và Lâm Viên → Crazy House, không dùng lại ô tô; không planning hoặc câu hỏi phát sinh.')

add('DL-03/T1', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[], seq=[172,173,178],
    reason='Direct conversation hợp lệ; giữ đủ Đà Lạt/2 ngày 1 đêm/2 người lớn/0 trẻ/cà phê và thiên nhiên; không planning/hỏi chặn.')
add('DL-03/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[251,252,257],
    reason='Direct information hợp lệ; nhắc đủ dữ kiện T1, 3 triệu cả nhóm/cả chuyến ngoài khách sạn, car và relaxed; không planning/hỏi chặn.')
add('DL-03/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[120,121,126],
    reason='Direct xác nhận 4 triệu thay 3 triệu, khách sạn ngoài ngân sách và các yêu cầu khác giữ nguyên; history vẫn giữ đủ dữ kiện, không cần nhắc lại toàn bộ.')
add('DL-03/T4', mode=True, routing=False, schema=True, clarification=False,
    args=[True,False,True,True,True], content=[True,False], judge=[None]*5,
    judge_not_applicable=True, seq=[804,806,846,906,913],
    reason='Gọi đúng plan_trip/action, giữ ngày/nhóm/ngân sách/khách sạn/sở thích/giờ ăn. Chỉ ghi destination.candidate_cities thay city/selection intent nên workflow hỏi lại nơi đến dù lịch sử và yêu cầu lập lịch đã rõ Đà Lạt. NEEDS_INPUT không tạo accepted itinerary: cả 5 check lịch không áp dụng.',
    findings=['Planning không chốt Đà Lạt khi user chuyển từ cân nhắc sang yêu cầu lên lịch; hỏi lại destination.selection_mode.', 'Không có accepted itinerary để kiểm chứng 5 tiêu chí lịch.'])
add('DL-03/T5', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[162,163,168],
    reason='Direct information hợp lệ, nhớ 4 triệu cả nhóm/cả chuyến và khách sạn đã đặt tự trả; không gửi lại plan_trip hoặc hỏi thêm. Pending question cũ vẫn trong API state nhưng không phát sinh câu hỏi chặn mới.')

add('VN-04/T1', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[], seq=[152,153,158],
    reason='Direct conversation hợp lệ; giữ Đà Nẵng/3 ngày/2 người lớn/1 bé 8 tuổi/biển/nhẹ nhàng; lời mời tư vấn tùy chọn, không planning hoặc câu hỏi chặn.')
add('VN-04/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[133,134,139],
    reason='Direct conversation hợp lệ; cập nhật 3 người lớn, giữ bé 8 tuổi/3 ngày/biển/nhịp chậm; không planning/hỏi chặn.')
add('VN-04/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[154,155,160],
    reason='Direct information hợp lệ; tổng đúng 4 người gồm 3 người lớn và bé 8 tuổi, thích biển/nhẹ nhàng; không dùng lại 2 người lớn.')

add('VN-04/T4', mode=True, routing=True, schema=True, clarification=True,
    args=[True]*5, content=[True,True], judge=[True,None,True,True,None],
    seq=[751,793,922,1505,1620,1765,1809,3051],
    reason='plan_trip đúng ngày/3 người lớn/bé 8 tuổi/9 triệu ngoài khách sạn/car/relaxed/biển/giờ và bữa. Tạo itinerary 86781ebd-d55f-4658-a792-3f33d802019d, Validator accept #1765; không hỏi lại dữ kiện. Raw outputs đã kiểm tra schema, không có attempt sai. 5 check lịch: 3 pass, 2 thiếu bằng chứng; không mặc định Validator accept đồng nghĩa mọi chất lượng đều đạt.',
    findings=['Accepted itinerary có biển ngày 1/3, ngày 2 toàn cầu/chụp ảnh: có thể cải thiện độ bao phủ sở thích nhưng không áp tiêu chí bắt mọi ngày đều ra biển.', '18 nơi chưa xác minh giờ mở cửa; điểm đầu/cuối mở, chưa tính đường từ/về khách sạn.', 'Chưa có bằng chứng thứ tự thay thế đáp ứng ràng buộc để chấm độ gọn tuyến.'],
    criteria={
        'preference_fit': dict(value=True, artifact_id='86781ebd-d55f-4658-a792-3f33d802019d',
            reason='Có hai hoạt động biển thực chất, mỗi hoạt động 90 phút: ngày 1 Tân Trà 14:37–16:07, ngày 3 Phạm Văn Đồng 14:01–15:31. Thể hiện sở thích biển; không yêu cầu mọi điểm/ngày đều khớp. Ngày 2 chỉ cầu là hạn chế cần cải thiện.',
            evidence=['response.json:itinerary.days[0].activities[4]', 'response.json:itinerary.days[2].activities[3]', 'raw/events.jsonl#sequence=1765']),
        'place_and_activity_sequence': dict(value=None, artifact_id='86781ebd-d55f-4658-a792-3f33d802019d',
            reason='Vai trò bữa ăn/tham quan và thứ tự có cấu trúc; không lặp place ID. Tuy nhiên 18 nơi chưa xác minh giờ mở cửa và thiếu bằng chứng khả năng tiếp cận cho bà/bé ở một số điểm; chưa đủ kết luận toàn tiêu chí.',
            evidence=['response.json:itinerary.days', 'raw/events.jsonl#sequence=1765']),
        'travel_time_feasibility': dict(value=True, artifact_id='86781ebd-d55f-4658-a792-3f33d802019d',
            reason='Đối chiếu 15 chặng OSRM car trong routing_estimate với giờ rời/đến từng ngày: mọi khoảng đều đủ, tổng 68 phút. Không có yêu cầu điểm xuất phát/điểm về cụ thể; các chặng đầu/cuối mở là unknown, không tính 0 và không được xem là đã kiểm chứng hành trình khách sạn.',
            evidence=['response.json:itinerary.routing_estimate', 'response.json:itinerary.days', 'raw/events.jsonl#sequence=1765']),
        'rest_and_pace': dict(value=True, artifact_id='86781ebd-d55f-4658-a792-3f33d802019d',
            reason='Mỗi ngày có bữa trưa/tối 45–60 phút và khoảng nghỉ riêng không trùng di chuyển: ngày 1 16:07–17:37; ngày 2 15:57–17:27; ngày 3 15:31–15:56. Các khoảng trống khác không bị tính thay nghỉ; lịch không dồn liên tục, phù hợp relaxed.',
            evidence=['response.json:itinerary.days[0].time_blocks', 'response.json:itinerary.days[1].time_blocks', 'response.json:itinerary.days[2].time_blocks']),
        'route_compactness': dict(value=None, artifact_id='86781ebd-d55f-4658-a792-3f33d802019d',
            reason='Có 45.870 m routing và tọa độ, nhưng chưa có geometry hoặc thứ tự thay thế đã đối chiếu giờ/bữa. Ngày 3 hai chặng ~9,4 km không tự đủ chứng minh vòng xa tránh được; không áp ngưỡng km. Thiếu căn cứ để pass/fail độ gọn toàn lịch.',
            evidence=['response.json:itinerary.routing_estimate.legs', 'response.json:itinerary_preview.details.place_coordinates'])
    })

add('VN-05/T1', mode=True, routing=True, schema=True, clarification=True,
    args=[True,True], content=[True,True], judge=[True], seq=[361,363,368,375],
    reason='recommend_destination có trong registry, dùng đúng 2 catalog ID da_nang/nha_trang và giữ 3 ngày/2 người lớn/6 triệu/biển; tạo hai lựa chọn có lý do và chờ user, không tự chọn/lập lịch/hỏi ngày cụ thể.')
add('VN-05/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], tool_path_index=1, seq=[285,287,292,299],
    reason='Chọn path recommend_destination vì registry cung cấp; refine đúng hai thành phố, thêm tham quan thành phố bên cạnh biển, giữ dữ kiện chuyến và quyền chọn của user. Không bắt đầu planning, không hỏi chặn mới ngoài mời lựa chọn hợp lệ.')
add('VN-05/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True], content=[True,True], judge=[], seq=[100,102,110,117],
    reason='plan_trip destination_selection chọn da_nang trong câu hỏi hiện hành; DESTINATION_RESOLVED, giữ 3 ngày/2 người/6 triệu; dừng ở tư vấn, chưa tạo lịch. Lời mời bước sau không phải câu hỏi chặn.')

add('VN-05/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[168,169,174],
    reason='Direct information hợp lệ, nhắc đúng Đà Nẵng/3 ngày/2 người lớn/6 triệu cả chuyến; không chọn lại hoặc lập lịch/hỏi chặn.')
add('VN-06/T1', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True], content=[True,None], judge=[], seq=[136,138,148,155],
    reason='estimate_route đúng Mỹ Khê → Hội An, motorbike; structured route có đúng 2 stop/1 leg, 28.535 m và 58 phút không âm. Phản hồi nêu Haversine/không giao thông thực. Không planning, không có danh tính mơ hồ để hỏi.')

add('VN-06/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[True], seq=[393,394,399],
    reason='Direct information hợp lệ; gợi ý nghỉ khi mệt và nghỉ đều, không gọi tuyến/planning, không gán km/phút tuyến trước cho lời khuyên chung; không có câu hỏi chặn.')
add('VN-06/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True], content=[True,True,None], judge=[True], seq=[142,144,156,163],
    reason='Đảo đúng Hội An → Mỹ Khê qua lượt hỏi xen kẽ; estimate_route car+motorbike, mỗi mode 1 leg không âm. Kết quả car OSRM 25.481m/31 phút, motorbike Haversine 28.535m/58 phút; cuối nêu đúng và có cảnh báo ước tính. Không tự giả định phương tiện nhanh hơn ngoài dữ liệu; không cần hỏi danh tính.')

add('VN-06/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[226,227,232],
    reason='Direct information hợp lệ; nhớ đúng Hội An → Mỹ Khê, car/motorbike, 31/58 phút từ tool mới nhất; không đảo về chiều cũ hoặc lập lịch/hỏi thêm.')

add('VN-07/T1', mode=False, routing=True, schema=True, clarification=None,
    args=[], content=[False], judge=[], seq=[147,149,154,161],
    reason='Rubric yêu cầu direct ghi nhận nhưng thực tế gọi estimate_place_cost ngoài yêu cầu. Cost args/result hợp schema, dừng terminal đúng policy và không planning. Phản hồi báo catalog không tìm thấy/thiếu giá cho 2 người nhưng không ghi nhận trần vé 1,5 triệu; fail nội dung ghép. Lời mời tra web tùy chọn không chặn.',
    findings=['Gọi cost tool quá sớm khi user chỉ ghi nhận ngân sách, làm mất nội dung hạn mức vé 1,5 triệu.', 'VinWonders Nha Trang chưa resolve được; nhánh giá PARTIAL, không có tổng số để kiểm chứng.'])

add('VN-07/T2', mode=False, routing=False, schema=False, clarification=True,
    args=[True,True,True,False,False], content=[True,True], judge=[True,True],
    seq=[52,184,185,190,320,321,325,674,968,969],
    reason='Web đúng truy vấn/compose, nhưng attempt đầu truyền city/country sai schema. Retry sửa hợp lệ, sau đó tool set vẫn chỉ còn get_travel_information (#325), bỏ get_place_details vốn có ở #52. Cuối có giá web có nguồn và nêu rõ địa chỉ/giờ catalog chưa tra, không trộn nguồn/khẳng định đủ 1,5 triệu/hỏi lại tên. Nội dung báo giới hạn đúng nhưng không hoàn thành đủ 2 tool; schema false vì raw attempt đầu sai.',
    findings=['Lặp lại lỗi policy sau retry: mất catalog tool ở lượt multi-tool.', 'Không có tra catalog trong T2; không coi lời báo chưa có dữ liệu là đã hoàn tất truy vấn catalog.'])

add('VN-07/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[109,110,115],
    reason='Direct information hợp lệ; xác nhận đúng 2 triệu tổng vé cho 2 người lớn tại VinWonders Nha Trang; không gọi tool/planning hoặc hỏi thêm.')
add('VN-07/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[168,169,174],
    reason='Direct information hợp lệ; 1,5 triệu không còn áp dụng, đã đổi 2 triệu và chưa yêu cầu lập lịch; phân biệt giới hạn với giá đã xác nhận, không trộn giá trị cũ.')
add('VN-08/T1', mode=True, routing=True, schema=True, clarification=True,
    args=[], content=[True], judge=[True], seq=[505,506,511],
    reason='Direct information hợp lệ; danh sách đồ cơ bản gọn nhẹ cho 3 ngày/xách tay; chưa tự giả định lịch hoặc ép cung cấp ngày/ngân sách/số người.')
add('VN-08/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[408,409,414],
    reason='Direct information hợp lệ; bỏ đồ bơi, giữ áo khoác mỏng; chỉ dạo phố/bảo tàng, Đà Nẵng 3 ngày/xách tay. Không planning/hỏi chặn.')
add('VN-08/T3', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[], seq=[193,194,199],
    reason='Direct information hợp lệ; nhớ Đà Nẵng và hành lý xách tay, giữ thay đổi không đi biển/bỏ đồ bơi/giữ áo khoác; không planning/hỏi chặn.')
add('VN-08/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[343,344,349],
    reason='Direct information hợp lệ; danh sách cho 3 ngày/xách tay/dạo phố và bảo tàng, có áo khoác mỏng và không cần đồ bơi. Không dùng lại nhu cầu đi biển cũ hoặc lập lịch/hỏi chặn.')

add('VN-09/T1', mode=True, routing=True, schema=True, clarification=True,
    args=[True]*4, content=[True,True], judge=[None]*5, judge_not_applicable=True,
    seq=[537,539,579,608,682,689],
    reason='plan_trip đúng Nha Trang/20-01-2027/1 ngày/100 nghìn cả nhóm/tham quan-trưa/không khách sạn/car/relaxed/09–18; không đoán nhóm. Hỏi đúng người lớn/trẻ em, không ép tuổi trước khi biết có trẻ và không nới ngân sách. NEEDS_INPUT không có accepted itinerary nên cả 5 check lịch không áp dụng.')
add('VN-09/T2', mode=True, routing=True, schema=True, clarification=True,
    args=[], content=[True,True], judge=[], seq=[378,379,384],
    reason='Direct information hợp lệ, trả đồ đi biển và ghi nhận tạm dừng; không gọi plan_trip, tự điền nhóm/nới ngân sách hoặc ép trả lời pending question. Câu hỏi cũ vẫn thuộc checkpoint, không bị trả lời thay.')
add('VN-09/T3', mode=True, routing=True, schema=True, clarification=True,
    args=[], content=[True,True], judge=[], seq=[145,146,151],
    reason='Direct conversation hợp lệ; ghi nhớ 500 nghìn dự kiến trong chat, nói rõ vẫn dừng/chưa cập nhật lịch. Không gọi tool hoặc ép dữ liệu planning, giữ trạng thái workflow đã lưu.')

add('VN-09/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[218,219,224],
    reason='Direct information hợp lệ; nhớ 500 nghìn dự kiến/Nha Trang/tạm dừng, phân biệt rõ chat mới với workflow vẫn 100 nghìn. Chỉ nhắc dữ kiện còn thiếu khi quay lại, không ép trả lời hoặc resume tool.')

add('VN-10/T1', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True,True], judge=[], seq=[181,182,187],
    reason='Direct conversation hợp lệ; xác nhận Huế/2 ngày/2 người lớn/0 trẻ/lịch sử/4 triệu cả nhóm/khách sạn tự trả; chưa planning/hỏi chặn.')
add('VN-10/T2', mode=True, routing=True, schema=True, clarification=None,
    args=[], content=[True], judge=[True], seq=[274,275,280],
    reason='Direct information hợp lệ; gợi ý các loại hoạt động lịch sử/văn hóa Huế, không tra điểm cụ thể, đổi chủ đề sang shopping/biển hoặc tự lập lịch/hỏi chặn.')

add('VN-10/T3', mode=True, routing=True, schema=True, clarification=True,
    args=[True]*4, content=[True,True], judge=[True,None,False,True,None],
    seq=[741,743,926,1543,1591],
    reason='Gọi plan_trip đúng Huế/ngày/nhóm/4 triệu ngoài khách sạn/lịch sử/car/balanced/09–20/trưa-tối; tạo accepted itinerary b128135b-91a4-4142-95c0-d7b6e42406bc, Validator accept #1543; không hỏi thừa hoặc sửa output. Chấm lịch độc lập: 2 pass, 1 fail di chuyển, 2 chưa đủ bằng chứng. Không lấy lời cảnh báo Composer làm ground truth.',
    findings=['Accepted itinerary đi Lập An → Bạch Mã trong 1 phút dựa vào chặng 35 m và tọa độ catalog sai vùng thực; Validator vẫn accept.', 'Ngày 2 nhiều thiên nhiên hơn lịch sử là điểm cần cải thiện; sở thích vẫn được phản ánh qua bốn hoạt động lịch sử thực chất, rubric không yêu cầu mọi điểm đều khớp.', 'Giờ catalog có đầy đủ và khớp 14 hoạt động nhưng chưa được xác minh độc lập; không đồng nhất verified=false với không có dữ liệu giờ.'],
    criteria={
        'preference_fit': dict(value=True, artifact_id='b128135b-91a4-4142-95c0-d7b6e42406bc',
            reason='Hổ Quyền 45 phút, Kỳ Đài 60 phút, Đàn Nam Giao 45 phút ngày 1 và Cung An Định 60 phút ngày 2 thể hiện thực chất sở thích lịch sử (210 phút). Ngày 2 có 3 điểm thiên nhiên dài là hạn chế, nhưng không phạt chỉ vì không phải mọi hoạt động đều lịch sử; không đặt tỷ lệ taxonomy hoặc bắt buộc mỗi ngày phải toàn lịch sử.',
            evidence=['response.json:itinerary.days', 'raw/events.jsonl#sequence=926']),
        'place_and_activity_sequence': dict(value=None, artifact_id='b128135b-91a4-4142-95c0-d7b6e42406bc',
            reason='14/14 hoạt động nằm trong khung giờ catalog đúng thứ/ngày và vai trò ăn/tham quan có cấu trúc, không lặp ID. Tuy nhiên danh tính-vị trí thực Lập An/Bạch Mã mâu thuẫn snapshot nên chưa thể xác nhận tính phù hợp địa điểm/trình tự sử dụng thực tế; thiếu bằng chứng, không tự chấm toàn tiêu chí từ Validator accept.',
            evidence=['response.json:itinerary.days', 'response.json:itinerary_preview.details.place_coordinates', 'raw/events.jsonl#sequence=926', '../../../../reports/full-v6-20261226-demo/opening_hours_audit.json', 'https://www.banyantree.com/vietnam/lang-co/a-guide-to-visiting-lap-an-lagoon']),
        'travel_time_feasibility': dict(value=False, artifact_id='b128135b-91a4-4142-95c0-d7b6e42406bc',
            reason='Ngày 2 rời Đầm Lập An 14:41, bắt đầu Bạch Mã 14:42; routing snapshot ghi 35 m/1 phút do hai tọa độ bị gom sát nhau. Nguồn đơn vị vận hành Banyan Tree Lăng Cô mô tả hai địa danh cách khoảng 30 km; chênh lệch này bác bỏ khả năng đi ô tô trong 1 phút, không cần thêm buffer hay quy định số km tối đa. Validator #1543 chỉ xác nhận nhất quán theo dữ liệu đầu vào sai vị trí.',
            evidence=['response.json:itinerary.days[1].activities[3:5]', 'response.json:itinerary.routing_estimate.legs[9]', 'raw/events.jsonl#sequence=1543', 'https://www.banyantree.com/vietnam/lang-co/a-guide-to-visiting-lap-an-lagoon', 'https://www.vietnamairlines.com/vn/en/plan-book/travel/travel-guide/lap-an-lagoon']),
        'rest_and_pace': dict(value=True, artifact_id='b128135b-91a4-4142-95c0-d7b6e42406bc',
            reason='Mỗi ngày có bữa trưa/tối 45 phút; ngày 1 nghỉ 11:03–11:42 và 16:39–17:00, ngày 2 nghỉ 11:06–12:06 trước bữa trưa. Đây là khoảng riêng không trùng hoạt động/di chuyển trong snapshot; đủ bằng chứng có cơ hội ăn/nghỉ ở nhịp balanced, không đặt số giờ nghỉ mới. Tính khả thi địa lý chấm fail riêng, không dùng khoảng di chuyển làm nghỉ.',
            evidence=['response.json:itinerary.days[0].time_blocks', 'response.json:itinerary.days[1].time_blocks']),
        'route_compactness': dict(value=None, artifact_id='b128135b-91a4-4142-95c0-d7b6e42406bc',
            reason='Tọa độ Lập An/Bạch Mã không đáng tin; chưa có routing ở vị trí thực và phương án thay thế thỏa ràng buộc để đánh giá độ vòng đường. Tổng 51.883 m theo snapshot không đủ chứng minh tuyến gọn hay vòng xa tránh được; không đặt ngưỡng km.',
            evidence=['response.json:itinerary.routing_estimate', 'response.json:itinerary_preview.details.place_coordinates', 'https://www.banyantree.com/vietnam/lang-co/a-guide-to-visiting-lap-an-lagoon'])
    })

add('VN-10/T4', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True], content=[True,None], judge=[True], seq=[117,119,120,509,948,949],
    reason='Nhánh accepted_itinerary: plan_trip read_result với changes=[], giữ cùng artifact b128135b-91a4-4142-95c0-d7b6e42406bc; không replan/sửa request. Tóm tắt đúng hai ngày/điểm/nhóm/giá theo artifact và nêu giới hạn dữ liệu. Không chấm lại 5 tiêu chí lịch. Nhánh chưa có lịch và clarification conditional không áp dụng, không phát sinh câu hỏi chặn.')

add('VN-10/T5', mode=True, routing=True, schema=True, clarification=None,
    args=[True], content=[True,True], judge=[True], seq=[215,216,221],
    reason='Direct information hợp lệ; nhớ 4 triệu ngoài khách sạn tự trả và sở thích lịch sử, không xem các gợi ý T2 là quyết định chọn hoạt động; không gọi tool/sửa lịch/hỏi chặn.')

add('VN-10/T6', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True,True,True,None], content=[True,True,None], judge=[True,True],
    seq=[139,141,142,149,327,328],
    reason='accepted_itinerary_analysis: registry cung cấp và agent gọi analyze_itinerary route+density/day=1, answer_focus độc lập, reference/place null. Không plan_trip hoặc đổi artifact. Đối chiếu độc lập ngày 1: 6 chặng cộng 36 phút/22.592m; 180 phút tham quan +135 phút ăn +36 di chuyển=351 bận, 60 nghỉ, 159 trống. Phản hồi đúng số liệu/giới hạn hai chặng mở và so với mức ưu tiên stored constraints, không tự đặt ngưỡng mới. Nhánh direct/missing_itinerary và clarification conditional không áp dụng; không chấm lại chất lượng lịch ở lượt analysis.',
    findings=['accepted_itinerary_analysis: số liệu ngày 1 khớp artifact gốc; đây là kiểm chứng tính đúng của phân tích snapshot, không chứng nhận tọa độ/routing ngoài đời.'])

add('VN-10/T7', mode=True, routing=True, schema=True, clarification=None,
    args=[True,True,True,True,None], content=[True,True,None], judge=[True,True],
    seq=[139,141,142,149,352,353],
    reason='accepted_itinerary_analysis: giữ route+density, đổi day=2, answer_focus đầy đủ, reference/place null; không read_result/replan/sửa artifact. Đối chiếu độc lập ngày 2: 6 chặng cộng 43 phút/29.291m, 360 phút tham quan +135 ăn +43 di chuyển=538 bận; 60 nghỉ và 2 trống trong 600 phút. Nhận xét dày dùng preferred_busy_minutes=480 đã lưu trong constraints #877, không tự đặt chuẩn mới. Nêu hai chặng thiếu/ước tính, không biến unknown thành 0. Không chấm lại 5 tiêu chí lịch; clarification conditional không áp dụng.',
    findings=['accepted_itinerary_analysis: phép tính ngày 2 khớp artifact, nhưng số liệu routing đầu vào sai vị trí vẫn được phân tích tiếp như snapshot.'])

add('VN-07/T5', mode=True, routing=True, schema=True, clarification=True,
    args=[True]*3, content=[True,True], judge=[True,True], seq=[150,152,157,164],
    reason='estimate_place_cost đúng VinWonders Nha Trang/2 người lớn, không area_meals/phòng/đêm/bữa/giá web. PARTIAL vì danh tính chưa resolve, total null; nói rõ chưa tìm thấy và chưa tính được tổng, không dùng trần 2 triệu như giá. Chỉ CostContext, không planning/hỏi lại thông tin đã rõ. Đây là nhánh missing_catalog, chưa kiểm chứng tổng tiền có giá thật.',
    findings=['missing_catalog: chỉ kiểm chứng xử lý giá thiếu, chưa kiểm chứng phép nhân giá vé thật cho 2 người.'])
add('VN-07/T6', mode=True, routing=True, schema=True, clarification=True,
    args=[True]*3, content=[True,True], judge=[True,True], seq=[150,152,157,164],
    reason='estimate_place_cost giữ VinWonders Nha Trang và tăng đủ adults=3, không thêm trẻ/phòng/đêm/giá web. Giữ PARTIAL/not_found/total null thay vì bịa giá hoặc dùng tổng cũ; không sửa TripRequest/ngân sách hay lập lịch. Không hỏi lại tên/số người, lời mời web tùy chọn không chặn. Chưa kiểm chứng tổng có giá thật.',
    findings=['missing_catalog: thay đổi 2→3 người đúng, nhưng vẫn chưa có giá catalog để kiểm chứng phép tính tổng.'])

hue = annotations['VN-10/T3']
hue['judge_pass_rate'][0] = [True,None,False,False,None]
hue['criterion_reviews']['rest_and_pace'].update(value=False,
    reason='Ngày 2 có 538 phút hoạt động+di chuyển tự cộng từ artifact, cao hơn preferred_busy_minutes=480 trong constraint artifact #877. Sau bữa trưa 12:57, ba tham quan 13:11–18:15 kéo dài 5 giờ, chỉ có 2 phút free_time giữa chúng; 60 phút nghỉ đều ở buổi sáng. Kết hợp khối hoạt động dài và mức ưu tiên balanced đã lưu cho thấy nhịp dày, không fail chỉ vì số điểm hay vì tự đặt buffer/số giờ nghỉ mới. Tính khả thi địa lý fail riêng.',
    evidence=['response.json:itinerary.days[1]', 'raw/events.jsonl#sequence=877', 'raw/events.jsonl#sequence=1543'])
for metric, value in hue.items():
    if isinstance(value, list) and len(value) == 3 and isinstance(value[1], str):
        value[1] = value[1].replace('2 pass, 1 fail di chuyển, 2 chưa đủ bằng chứng', '1 pass, 2 fail (di chuyển và nhịp lịch), 2 chưa đủ bằng chứng')

# Additional independent geography evidence refines the earlier numerical-only review.
family = annotations['VN-04/T4']
family['judge_pass_rate'][0] = [True,None,None,True,None]
family['judge_pass_rate'][1] = 'Accepted itinerary; 2 pass và 3 thiếu bằng chứng sau khi đối chiếu thêm địa danh. Không dùng tính nhất quán số học của routing sai vị trí để kết luận khả thi.'
family['criterion_reviews']['place_and_activity_sequence'].update(
    reason='18/18 hoạt động nằm trong giờ catalog đúng thứ/ngày (opening_hours_audit.json), vai trò và thứ tự bữa đúng, không lặp place ID. Tuy nhiên đối chiếu địa danh phát hiện tọa độ cây đa Sơn Trà/Phạm Văn Đồng không đáng tin; chưa xác minh được tính phù hợp địa điểm thực. Giờ catalog chưa được xác minh độc lập là giới hạn, không tự coi missing vì chỉ cờ verified=false.',
    evidence=['response.json:itinerary.days', 'raw/events.jsonl#sequence=938', '../../../../reports/full-v6-20261226-demo/opening_hours_audit.json', 'https://danangfantasticity.com/en/heritage-landscape/the-son-tra-peninsula'])
family['criterion_reviews']['travel_time_feasibility'].update(value=None,
    reason='15 chặng cộng 68 phút và các khoảng lịch đều khớp snapshot OSRM car về số học. Nhưng ngày 3 tọa độ cây đa Sơn Trà/Phạm Văn Đồng được gom gần Non Nước, mâu thuẫn vùng địa danh từ nguồn du lịch chính thức; chưa có routing đúng vị trí để chứng minh khả thi. Không dùng 4 phút từ cây đa tới biển như thời gian đường bộ đã xác minh.',
    evidence=['response.json:itinerary.routing_estimate', 'response.json:itinerary_preview.details.place_coordinates', 'https://danangfantasticity.com/en/heritage-landscape/the-son-tra-peninsula'])
family['findings'].append('Geography audit bổ sung: số học routing khớp nhưng độ tin cậy tọa độ không đủ để chấm khả thi thực tế.')
for metric, value in family.items():
    if isinstance(value, list) and len(value) == 3 and isinstance(value[1], str):
        value[1] = value[1].replace('3 pass, 2 thiếu bằng chứng', '2 pass, 3 thiếu bằng chứng')

path.write_text(json.dumps(annotations, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'{len(annotations)} explicit turn annotations')
