from rest_framework import generics, permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from django.db import models
from .models import Project, ProjectMember, ProjectEnvironment
from .serializers import ProjectSerializer, ProjectCreateSerializer, ProjectMemberSerializer, ProjectEnvironmentSerializer

class ProjectListCreateView(generics.ListCreateAPIView):
    queryset = Project.objects.all()
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'owner', 'category']
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'updated_at', 'name']
    ordering = ['-created_at']
    
    def get_serializer_class(self):
        if self.request.method == 'POST':
            return ProjectCreateSerializer
        return ProjectSerializer
    
    def get_queryset(self):
        # 默认只显示用户参与的项目或自己创建的项目
        user = self.request.user
        return Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def get_all_projects(request):
    """获取项目列表（下拉选择等场景）。归属过滤（review P3-3）：普通用户仅见自己参与的项目，管理员全量。"""
    user = request.user
    qs = Project.objects.all()
    if not (user.is_staff or user.is_superuser):
        qs = qs.filter(models.Q(owner=user) | models.Q(members=user)).distinct()
    projects = qs.values('id', 'name', 'description', 'status')
    return Response(list(projects))

class ProjectDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ProjectSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # 对象级鉴权：仅项目所有者/成员可查看与修改；管理员可操作全部项目
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return Project.objects.all()
        return Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()

@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def add_project_member(request, project_id):
    try:
        project = Project.objects.get(id=project_id)
        if project.owner != request.user:
            return Response({'error': '无权限添加成员'}, status=status.HTTP_403_FORBIDDEN)
        
        serializer = ProjectMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(project=project)
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    except Project.DoesNotExist:
        return Response({'error': '项目不存在'}, status=status.HTTP_404_NOT_FOUND)

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def get_project_members(request, project_id):
    """获取项目成员列表"""
    try:
        project = Project.objects.get(id=project_id)
        
        # 检查用户是否有权限查看项目成员
        if not (project.owner == request.user or 
                ProjectMember.objects.filter(project=project, user=request.user).exists()):
            return Response({'error': '无权限查看项目成员'}, status=status.HTTP_403_FORBIDDEN)
        
        # 获取项目成员，包括项目所有者
        members = []
        
        # 添加项目所有者
        members.append({
            'id': project.owner.id,
            'username': project.owner.username,
            'email': project.owner.email,
            'first_name': project.owner.first_name,
            'last_name': project.owner.last_name,
            'role': 'owner'
        })
        
        # 添加项目成员
        project_members = ProjectMember.objects.filter(project=project).select_related('user')
        for member in project_members:
            members.append({
                'id': member.user.id,
                'username': member.user.username,
                'email': member.user.email,
                'first_name': member.user.first_name,
                'last_name': member.user.last_name,
                'role': member.role
            })
        
        return Response(members)
    except Project.DoesNotExist:
        return Response({'error': '项目不存在'}, status=status.HTTP_404_NOT_FOUND)

@api_view(['DELETE'])
@permission_classes([permissions.IsAuthenticated])
def remove_project_member(request, project_id, member_id):
    try:
        project = Project.objects.get(id=project_id)
        if project.owner != request.user:
            return Response({'error': '无权限删除成员'}, status=status.HTTP_403_FORBIDDEN)
        
        member = ProjectMember.objects.get(id=member_id, project=project)
        member.delete()
        return Response({'message': '成员删除成功'})
    except (Project.DoesNotExist, ProjectMember.DoesNotExist):
        return Response({'error': '项目或成员不存在'}, status=status.HTTP_404_NOT_FOUND)

class ProjectEnvironmentListCreateView(generics.ListCreateAPIView):
    serializer_class = ProjectEnvironmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        project_id = self.kwargs['project_id']
        return ProjectEnvironment.objects.filter(project_id=project_id)
    
    def perform_create(self, serializer):
        project_id = self.kwargs['project_id']
        serializer.save(project_id=project_id)


class ProjectEnvironmentProductionView(generics.GenericAPIView):
    """生产环境标记开关（POST，唯一可写 ``is_production`` 的入口）。

    背景：``ProjectEnvironmentListCreateView`` 只有 list / create 两个端点
    （无 update / delete），若 ``is_production`` 仅在创建时可写，
    存量环境将永远无法标记 → S4 的生产环境硬拦截形同虚设。
    这里只开一条**改单个布尔**的窄端点，不扩大通用写面。
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, project_id, env_id):
        user = request.user
        qs = Project.objects.all()
        if not (user.is_staff or user.is_superuser):
            qs = qs.filter(models.Q(owner=user) | models.Q(members=user)).distinct()
        project = qs.filter(id=project_id).first()
        if project is None:
            return Response({'error': '项目不存在或无权访问'}, status=status.HTTP_404_NOT_FOUND)

        env = ProjectEnvironment.objects.filter(id=env_id, project=project).first()
        if env is None:
            return Response({'error': '环境不存在'}, status=status.HTTP_404_NOT_FOUND)

        raw = request.data.get('is_production')
        if raw is None:
            return Response({'error': '缺少 is_production 参数'}, status=status.HTTP_400_BAD_REQUEST)
        if isinstance(raw, bool):
            env.is_production = raw
        else:
            env.is_production = str(raw).strip().lower() in ('1', 'true', 'yes', 'on')
        env.save(update_fields=['is_production'])
        return Response({
            'id': env.id, 'name': env.name, 'is_production': env.is_production,
        })