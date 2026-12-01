# -*- coding: utf-8 -*-
from celery import shared_task


@shared_task(bind=True, name='apps.automation_flow.tasks.run_automation_flow')
def run_automation_flow(self, flow_id):
    """主编排任务（显式路由 longrun，settings.CELERY_TASK_ROUTES）。"""
    from .services import run_flow
    run_flow(str(flow_id))
    return {'flow_id': str(flow_id), 'status': 'dispatched'}
